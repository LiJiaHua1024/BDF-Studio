"""Placement of imported vocal MIDI scores into existing projects."""
from __future__ import annotations

from typing import Any

from bdf_studio.core.editing import validate_project
from bdf_studio.core.models import EnvelopePoint, Note, Project, Track, TrackType
from bdf_studio.core.partial_clips import paste_vocal_notes


def _scaled_vocal_note(source: Note, scale: float) -> Note:
    """Scale one imported note into destination project tick units."""
    note = source.model_copy(deep=True)
    start_ticks = max(0, int(round(source.start_ticks * scale)))
    end_ticks = max(start_ticks + 1, int(round((source.start_ticks + source.duration_ticks) * scale)))
    note.start_ticks = start_ticks
    note.duration_ticks = end_ticks - start_ticks
    note.clip_id = None
    return note


def _automation_end_ticks(source: Track) -> int:
    """Return the exclusive end needed to contain the last pitch-automation point."""
    return max((int(point.ticks) + 1 for point in source.automation.pitch_cents), default=0)


def _copy_imported_pitch_automation(
    source: Track,
    destination: Track,
    pasted: list[Note],
    scale: float,
    arrangement_zero_ticks: int,
) -> None:
    """Copy scaled imported pitch automation into the owning durable clip.

    MIDI pitch bend is channel-wide, so every split voice receives the same scaled
    envelope. Exact-tick conflicts and automation outside an existing destination
    shell fail loudly rather than silently dropping performance data.
    """
    if not source.automation.pitch_cents or not pasted:
        return
    clip_ids = {note.clip_id for note in pasted}
    if len(clip_ids) != 1 or None in clip_ids:
        raise ValueError("imported vocal notes did not receive one durable clip owner")
    clip = next(item for item in destination.vocal_clips if item.id == pasted[0].clip_id)
    clip_end_limit = max(int(clip.start_ticks), int(clip.end_ticks) - 1)
    by_tick: dict[int, EnvelopePoint] = {}
    for point in sorted(source.automation.pitch_cents, key=lambda item: item.ticks):
        tick = arrangement_zero_ticks + max(0, int(round(point.ticks * scale)))
        if tick == int(clip.end_ticks):
            tick = clip_end_limit
        if not (clip.start_ticks <= tick < clip.end_ticks):
            raise ValueError("imported pitch automation falls outside the destination vocal clip shell")
        by_tick[tick] = EnvelopePoint(
            ticks=tick,
            value=point.value,
            curve=point.curve,
            voiced=point.voiced,
            absolute_pitch=point.absolute_pitch,
        )
    points = [by_tick[tick] for tick in sorted(by_tick)]
    existing = {int(point.ticks) for point in clip.automation.pitch_cents}
    if any(point.ticks in existing for point in points):
        raise ValueError("imported pitch automation conflicts with existing clip Vocal Control at the destination")
    clip.automation.pitch_cents.extend(points)
    clip.automation.pitch_cents.sort(key=lambda item: item.ticks)


def _expand_new_import_clip(destination: Track, clip_id: str | None, desired_start: int, desired_end: int) -> None:
    """Expand a newly created import shell to the source-file timeline span."""
    if not clip_id:
        return
    clip = next((item for item in destination.vocal_clips if item.id == clip_id), None)
    if clip is None:
        return
    desired_start = max(0, int(desired_start))
    desired_end = max(desired_start + 1, int(desired_end))
    if desired_start >= clip.start_ticks and desired_end <= clip.end_ticks:
        return
    new_start = min(int(clip.start_ticks), desired_start)
    new_end = max(int(clip.end_ticks), desired_end)
    for other in destination.vocal_clips:
        if other.id == clip.id:
            continue
        if new_start < other.end_ticks and new_end > other.start_ticks:
            raise ValueError("vocal score import source timeline would overlap an existing vocal clip")
    clip.start_ticks = new_start
    clip.duration_ticks = max(1, new_end - new_start)
    destination.vocal_clips.sort(key=lambda item: (item.start_ticks, item.id))



def place_imported_vocal_midi_project(
    project: Project,
    imported: Project,
    target_track_id: str | None = None,
    start_ticks: int = 0,
    source_format: str = "MIDI",
) -> dict[str, Any]:
    """Atomically place a parsed vocal MIDI project into an existing project.

    File tick zero maps to ``start_ticks`` and destination tempo remains authoritative.
    The first source melody uses the target vocal track when supplied; additional
    source/split voices are inserted immediately after it. Without a target, new
    vocal tracks are appended in source order. Voice allocation is already fixed by
    the importer; this function preserves those tracks rather than inventing a second
    interpretation. The operation is validated on a deep copy before committing.
    """
    start_ticks = int(start_ticks)
    if start_ticks < 0:
        raise ValueError(f"vocal {source_format} import start must be non-negative")
    source_tracks = [track for track in imported.tracks if track.notes]
    if not source_tracks:
        raise ValueError(f"{source_format} file contains no vocal score notes")

    target: Track | None = None
    if target_track_id:
        target = project.track(target_track_id)
        if target.type != TrackType.VOCAL:
            raise ValueError(f"vocal {source_format} drag import requires a vocal track or empty arrangement canvas")

    working = project.model_copy(deep=True)
    scale = project.ppq / max(1, imported.ppq)
    working_target = working.track(target_track_id) if target_track_id else None
    insert_at = len(working.tracks)
    if working_target is not None:
        insert_at = next(index for index, track in enumerate(working.tracks) if track.id == working_target.id) + 1

    touched: list[Track] = []
    results: list[dict[str, Any]] = []
    total_notes = 0
    for source_index, source in enumerate(source_tracks):
        if source_index == 0 and working_target is not None:
            destination = working_target
        else:
            destination = Track(
                name=source.name or f"Imported melody {source_index + 1}",
                type=TrackType.VOCAL,
                language=source.language,
                midi_channel=source.midi_channel,
                midi_program=source.midi_program,
            )
            working.tracks.insert(insert_at, destination)
            insert_at += 1

        scaled_notes = [_scaled_vocal_note(note, scale) for note in sorted(source.notes, key=lambda item: (item.start_ticks, item.pitch, item.id))]
        minimum = min(note.start_ticks for note in scaled_notes)
        before_clip_ids = {clip.id for clip in destination.vocal_clips or []}
        # paste_vocal_notes normalizes the first note to its target. Adding the source
        # minimum here makes file tick zero land exactly at the requested drop tick.
        pasted = paste_vocal_notes(working, destination.id, scaled_notes, start_ticks + minimum)
        clip_id = pasted[0].clip_id if pasted else None
        created_shell = bool(clip_id and clip_id not in before_clip_ids)
        if created_shell:
            source_end = max(
                max(note.end_ticks for note in source.notes),
                _automation_end_ticks(source),
            )
            max_note_end = max((note.end_ticks - start_ticks for note in pasted), default=1)
            max_auto_end = max(
                (max(0, int(round(point.ticks * scale))) + 1 for point in source.automation.pitch_cents),
                default=0,
            )
            scaled_end = max(1, int(round(source_end * scale)), max_note_end, max_auto_end)
            _expand_new_import_clip(destination, clip_id, start_ticks, start_ticks + scaled_end)
        _copy_imported_pitch_automation(source, destination, pasted, scale, start_ticks)
        touched.append(destination)
        total_notes += len(pasted)
        results.append({
            "track_id": destination.id,
            "track_name": destination.name,
            "source_track_name": source.name,
            "count": len(pasted),
            "clip_id": clip_id,
            "created_track": destination is not working_target,
        })

    validate_project(working)
    project.tracks = working.tracks
    project.updated_at = working.updated_at
    validate_project(project)
    return {
        "tracks": touched,
        "track_results": results,
        "vocal_tracks_imported": len(touched),
        "vocal_notes_imported": total_notes,
        "ppq_scaled": abs(scale - 1.0) > 1e-9,
        "tempo_map_imported": False,
    }
