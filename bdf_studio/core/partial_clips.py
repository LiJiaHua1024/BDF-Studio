"""Partial clip-range editing helpers.

ACE documents that dragging a selection over part of clips lets users copy/clone,
delete, split, deactivate, and move that covered part, but it does not document
edge inclusivity or fade ownership. BDF Studio uses explicit half-open tick ranges
[start, end), clips note/audio content at range boundaries, and gives newly cut
interior boundaries no artificial fade.
"""
from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from bdf_studio.core.editing import (
    AUTOMATION_KEYS,
    crop_audio_clip_temporal_metadata,
    split_note_object,
    validate_project,
)
from bdf_studio.core.freeze import FrozenTrackLockError
from bdf_studio.core.midi_clips import slice_controller_curves, strip_ai_instrument_expression_data
from bdf_studio.core.models import (
    CLIP_VOCAL_CONTROL_LANES,
    AudioClip,
    Breath,
    EnvelopePoint,
    MidiClip,
    MidiNote,
    Note,
    Project,
    TrackType,
    VocalAutomation,
    VocalClip,
    new_id,
)
from bdf_studio.core.payload_validation import coerce_vocal_paste_notes


def audio_clip_duration(project: Project, clip: AudioClip) -> int:
    return max(1, int(clip.duration_ticks or project.ppq * 8))


def _validate_range(start_ticks: int, end_ticks: int) -> tuple[int, int]:
    start = int(start_ticks)
    end = int(end_ticks)
    if start < 0 or end <= start:
        raise ValueError("clip range must be non-negative with end after start")
    return start, end


def _audio_piece(project: Project, source: AudioClip, start_ticks: int, end_ticks: int, *, fresh: bool) -> AudioClip:
    clip_start = int(source.start_ticks)
    duration = audio_clip_duration(project, source)
    clip_end = clip_start + duration
    start = max(clip_start, int(start_ticks))
    end = min(clip_end, int(end_ticks))
    if end <= start:
        raise ValueError("audio clip piece is empty")
    piece = source.model_copy(deep=True)
    if fresh:
        piece.id = new_id("clip")
    piece.start_ticks = start
    piece.duration_ticks = end - start
    piece.offset_ticks = max(0, int(source.offset_ticks or 0) + (start - clip_start))
    if start > clip_start:
        piece.fade_in_ticks = 0
    if end < clip_end:
        piece.fade_out_ticks = 0
    piece.fade_in_ticks = min(int(piece.fade_in_ticks or 0), piece.duration_ticks)
    piece.fade_out_ticks = min(int(piece.fade_out_ticks or 0), piece.duration_ticks)
    crop_audio_clip_temporal_metadata(
        project,
        piece,
        clip_start,
        duration,
        start,
        piece.duration_ticks,
        fresh_ids=fresh,
    )
    return piece


def cut_audio_clip_range(project: Project, source: AudioClip, start_ticks: int, end_ticks: int) -> list[AudioClip]:
    """Remove a half-open absolute-tick range from one audio clip."""
    start, end = _validate_range(start_ticks, end_ticks)
    clip_start = int(source.start_ticks)
    clip_end = clip_start + audio_clip_duration(project, source)
    overlap_start = max(clip_start, start)
    overlap_end = min(clip_end, end)
    if overlap_end <= overlap_start:
        return [source]
    if overlap_start <= clip_start and overlap_end >= clip_end:
        return []
    pieces: list[AudioClip] = []
    if overlap_start > clip_start:
        pieces.append(_audio_piece(project, source, clip_start, overlap_start, fresh=False))
    if overlap_end < clip_end:
        pieces.append(_audio_piece(project, source, overlap_end, clip_end, fresh=bool(pieces)))
    return pieces


def split_audio_clip_range(project: Project, source: AudioClip, start_ticks: int, end_ticks: int) -> list[AudioClip]:
    """Split out the selected part of one audio clip into contiguous pieces."""
    start, end = _validate_range(start_ticks, end_ticks)
    clip_start = int(source.start_ticks)
    clip_end = clip_start + audio_clip_duration(project, source)
    overlap_start = max(clip_start, start)
    overlap_end = min(clip_end, end)
    if overlap_end <= overlap_start or (overlap_start <= clip_start and overlap_end >= clip_end):
        return [source]
    ranges = []
    if overlap_start > clip_start:
        ranges.append((clip_start, overlap_start))
    ranges.append((overlap_start, overlap_end))
    if overlap_end < clip_end:
        ranges.append((overlap_end, clip_end))
    return [_audio_piece(project, source, a, b, fresh=index > 0) for index, (a, b) in enumerate(ranges)]


def _midi_notes_in_range(notes: Iterable[MidiNote], start: int, end: int, *, fresh_ids: bool) -> list[MidiNote]:
    result: list[MidiNote] = []
    for note in sorted(notes, key=lambda item: (item.start_ticks, item.pitch, item.id)):
        overlap_start = max(int(note.start_ticks), start)
        overlap_end = min(int(note.start_ticks) + int(note.duration_ticks), end)
        if overlap_end <= overlap_start:
            continue
        result.append(note.model_copy(update={
            "id": new_id("midinote") if fresh_ids else note.id,
            "start_ticks": overlap_start - start,
            "duration_ticks": overlap_end - overlap_start,
        }))
    return result


def midi_clip_piece(source: MidiClip, start_ticks: int, end_ticks: int, *, fresh: bool = True) -> MidiClip:
    """Copy the half-open absolute-tick portion of a MIDI clip as a standalone clip."""
    start, end = _validate_range(start_ticks, end_ticks)
    clip_start = int(source.start_ticks)
    clip_end = clip_start + int(source.duration_ticks)
    overlap_start = max(clip_start, start)
    overlap_end = min(clip_end, end)
    if overlap_end <= overlap_start:
        raise ValueError("MIDI clip piece is empty")
    local_start = overlap_start - clip_start
    local_end = overlap_end - clip_start
    piece = source.model_copy(deep=True)
    piece.id = new_id("midiclip") if fresh else source.id
    piece.start_ticks = overlap_start
    piece.duration_ticks = overlap_end - overlap_start
    piece.notes = _midi_notes_in_range(source.notes, local_start, local_end, fresh_ids=fresh)
    if local_start > 0:
        piece.fade_in_ticks = 0
    if overlap_end < clip_end:
        piece.fade_out_ticks = 0
    piece.fade_in_ticks = min(int(piece.fade_in_ticks or 0), piece.duration_ticks)
    piece.fade_out_ticks = min(int(piece.fade_out_ticks or 0), piece.duration_ticks)
    piece.controller_curves = slice_controller_curves(source.controller_curves, local_start, local_end)
    return piece


def _midi_piece_for_span(source: MidiClip, absolute_start: int, absolute_end: int, *, preserve_id: bool) -> MidiClip:
    piece = midi_clip_piece(source, absolute_start, absolute_end, fresh=not preserve_id)
    if preserve_id:
        piece.id = source.id
        piece.notes = [note.model_copy(update={"id": note.id}) for note in piece.notes]
    return piece


def cut_midi_clip_range(source: MidiClip, start_ticks: int, end_ticks: int) -> list[MidiClip]:
    start, end = _validate_range(start_ticks, end_ticks)
    clip_start = int(source.start_ticks)
    clip_end = clip_start + int(source.duration_ticks)
    overlap_start = max(clip_start, start)
    overlap_end = min(clip_end, end)
    if overlap_end <= overlap_start:
        return [source]
    if overlap_start <= clip_start and overlap_end >= clip_end:
        return []
    pieces: list[MidiClip] = []
    if overlap_start > clip_start:
        pieces.append(_midi_piece_for_span(source, clip_start, overlap_start, preserve_id=True))
    if overlap_end < clip_end:
        pieces.append(_midi_piece_for_span(source, overlap_end, clip_end, preserve_id=not pieces))
    return pieces


def split_midi_clip_range(source: MidiClip, start_ticks: int, end_ticks: int) -> list[MidiClip]:
    start, end = _validate_range(start_ticks, end_ticks)
    clip_start = int(source.start_ticks)
    clip_end = clip_start + int(source.duration_ticks)
    overlap_start = max(clip_start, start)
    overlap_end = min(clip_end, end)
    if overlap_end <= overlap_start or (overlap_start <= clip_start and overlap_end >= clip_end):
        return [source]
    ranges = []
    if overlap_start > clip_start:
        ranges.append((clip_start, overlap_start))
    ranges.append((overlap_start, overlap_end))
    if overlap_end < clip_end:
        ranges.append((overlap_end, clip_end))
    return [_midi_piece_for_span(source, a, b, preserve_id=index == 0) for index, (a, b) in enumerate(ranges)]



def _vocal_track(project: Project, track_id: str):
    track = project.track(track_id)
    if track.type != TrackType.VOCAL:
        raise ValueError("vocal note range operations require a vocal track")
    return track


def _vocal_clip_group_plan_for_clips(clips: list[VocalClip], notes: list[Note], operation: str) -> tuple[str, int | str, int | None]:
    """Plan durable clip membership for one atomically placed note group.

    BDF Studio explicitly bounds undocumented partial-clip semantics: a pasted/moved
    group either fits completely inside one existing durable clip, or it must clear
    every clip boundary so a new exact clip shell can own it. Boundary-crossing
    placements are rejected instead of silently overlapping durable clip shells.
    """
    clips = list(clips or [])
    containing_ids: list[str] = []
    for note in notes:
        note_start = int(note.start_ticks)
        note_end = note_start + int(note.duration_ticks)
        containing = []
        intersecting = []
        for clip in clips:
            clip_start = int(clip.start_ticks)
            clip_end = clip_start + int(clip.duration_ticks)
            overlaps = note_start < clip_end and note_end > clip_start
            if clip_start <= note_start and note_end <= clip_end:
                containing.append(clip)
            elif overlaps:
                intersecting.append(clip)
        if containing:
            containing_ids.append(containing[-1].id)
        elif intersecting:
            raise ValueError(f"{operation} crosses a durable vocal clip boundary; move the whole clip or choose a clear destination")
    if containing_ids:
        if len(containing_ids) != len(notes) or len(set(containing_ids)) != 1:
            raise ValueError(f"{operation} must fit fully inside one durable vocal clip or completely clear all clip boundaries")
        return ("existing", containing_ids[0], None)
    start = min(int(note.start_ticks) for note in notes)
    end = max(int(note.start_ticks) + int(note.duration_ticks) for note in notes)
    for clip in clips:
        clip_start = int(clip.start_ticks)
        clip_end = clip_start + int(clip.duration_ticks)
        if start < clip_end and end > clip_start:
            raise ValueError(f"{operation} crosses a durable vocal clip boundary; move the whole clip or choose a clear destination")
    return ("new", start, end)


def _vocal_clip_group_plan(track, notes: list[Note], operation: str) -> tuple[str, int | str, int | None]:
    return _vocal_clip_group_plan_for_clips(list(track.vocal_clips or []), notes, operation)


def _apply_vocal_clip_group_plan(track, notes: list[Note], plan: tuple[str, int | str, int | None]) -> None:
    kind, first, second = plan
    if kind == "existing":
        clip_id = str(first)
    else:
        clip = VocalClip(name="Vocal Clip", start_ticks=int(first), duration_ticks=max(1, int(second or 0) - int(first)))
        track.vocal_clips = sorted([*(track.vocal_clips or []), clip], key=lambda item: (item.start_ticks, item.id))
        clip_id = clip.id
    for note in notes:
        note.clip_id = clip_id


def _split_vocal_clip_objects_at_range(track, start: int, end: int) -> list[VocalClip]:
    """Split durable vocal clip shells at one half-open arrangement range.

    Vocal clips store no hidden local note data in BDF Studio, so this is an explicit
    shell-only split; lyric-bearing note content is split separately with the real
    phoneme continuation rules. The chronologically first piece preserves the source
    clip identity, matching MIDI clip range editing, and clip-owned Vocal Control
    automation is localized and boundary-interpolated onto each resulting shell.
    """
    result: list[VocalClip] = []
    for source in sorted(track.vocal_clips or [], key=lambda item: (item.start_ticks, item.id)):
        clip_start = int(source.start_ticks)
        clip_end = clip_start + int(source.duration_ticks)
        overlap_start = max(clip_start, start)
        overlap_end = min(clip_end, end)
        if overlap_end <= overlap_start:
            result.append(source.model_copy(deep=True))
            continue
        ranges: list[tuple[int, int]] = []
        if overlap_start > clip_start:
            ranges.append((clip_start, overlap_start))
        ranges.append((overlap_start, overlap_end))
        if overlap_end < clip_end:
            ranges.append((overlap_end, clip_end))
        for index, (piece_start, piece_end) in enumerate(ranges):
            piece = source.model_copy(deep=True)
            if index:
                piece.id = new_id("vocalclip")
            if len(ranges) > 1 or piece_start != clip_start or (piece_end - piece_start) != int(source.duration_ticks):
                piece.render_path = None
                piece.render_revision = 0
                piece.render_fingerprint = None
                piece.render_preroll_seconds = 0.0
            piece.start_ticks = piece_start
            piece.duration_ticks = max(1, piece_end - piece_start)
            if len(ranges) > 1:
                _filter_vocal_clip_automation_to_shell(piece)
                for lane in CLIP_VOCAL_CONTROL_LANES:
                    source_points = getattr(source.automation, lane)
                    if not source_points:
                        continue
                    for cut_tick in (
                        *([] if piece_start == clip_start else [piece_start]),
                        *([] if piece_end == clip_end else [piece_end]),
                    ):
                        boundary = _automation_boundary_point(source_points, cut_tick)
                        if boundary is not None:
                            setattr(piece.automation, lane, _upsert_automation_point(getattr(piece.automation, lane), boundary))
            result.append(piece)
    return sorted(result, key=lambda item: (item.start_ticks, item.id))


def _shift_vocal_clip_automation(clip: VocalClip, delta_ticks: int) -> None:
    """Translate clip-owned Vocal Control points by a horizontal arrangement delta."""
    if not delta_ticks:
        return
    for lane in VocalAutomation.model_fields:
        shifted_points = []
        for point in getattr(clip.automation, lane):
            copied = point.model_copy(deep=True)
            copied.ticks = max(0, int(copied.ticks) + delta_ticks)
            shifted_points.append(copied)
        setattr(clip.automation, lane, sorted(shifted_points, key=lambda pt: pt.ticks))


def _assign_vocal_clip_membership(notes: list[Note], clips: list[VocalClip]) -> None:
    for note in notes:
        note_start = int(note.start_ticks)
        note_end = note_start + int(note.duration_ticks)
        containing = [
            clip for clip in clips
            if int(clip.start_ticks) <= note_start and note_end <= int(clip.start_ticks) + int(clip.duration_ticks)
        ]
        note.clip_id = containing[-1].id if containing else None


def _validate_vocal_clip_layout(clips: list[VocalClip], operation: str) -> None:
    ordered = sorted(clips, key=lambda item: (item.start_ticks, item.id))
    for previous, following in zip(ordered, ordered[1:], strict=False):
        previous_end = int(previous.start_ticks) + int(previous.duration_ticks)
        if int(following.start_ticks) < previous_end:
            raise ValueError(f"{operation} destination overlaps an existing vocal clip")


def _complete_moving_vocal_clip_shells(clips: list[VocalClip], moving_notes: list[Note], operation: str) -> list[VocalClip]:
    """Return clips plus an exact new shell for moving notes not owned by moved shells."""
    if not moving_notes:
        return sorted(clips, key=lambda item: (item.start_ticks, item.id))
    contained = []
    orphaned = []
    for note in moving_notes:
        note_start = int(note.start_ticks)
        note_end = note_start + int(note.duration_ticks)
        owners = [clip for clip in clips if int(clip.start_ticks) <= note_start and note_end <= int(clip.start_ticks) + int(clip.duration_ticks)]
        (contained if owners else orphaned).append(note)
    if contained and orphaned:
        raise ValueError(f"{operation} found inconsistent durable vocal clip membership; reload or repair the project before moving a partial range")
    result = list(clips)
    if orphaned:
        plan = _vocal_clip_group_plan_for_clips(result, orphaned, operation)
        if plan[0] == "new":
            start = int(plan[1])
            end = int(plan[2] or start)
            result.append(VocalClip(name="Vocal Clip", start_ticks=start, duration_ticks=max(1, end - start)))
    result = sorted(result, key=lambda item: (item.start_ticks, item.id))
    _validate_vocal_clip_layout(result, operation)
    return result


def vocal_note_piece(project: Project, track, note: Note, start_ticks: int, end_ticks: int, *, fresh_id: bool = True) -> Note:
    """Copy one overlapping vocal note clipped to an absolute half-open range.

    Boundary pieces are produced with the same phoneme/pitch/vibrato continuation logic
    as piano-roll note splitting; failures inside unrepresentable vibrato transitions
    are surfaced instead of silently fabricating timing.
    """
    start, end = _validate_range(start_ticks, end_ticks)
    note_start = int(note.start_ticks)
    note_end = note_start + int(note.duration_ticks)
    overlap_start = max(note_start, start)
    overlap_end = min(note_end, end)
    if overlap_end <= overlap_start:
        raise ValueError("vocal note piece is empty")
    current = note.model_copy(deep=True)
    if overlap_start > note_start:
        _, current = split_note_object(project, track, current, overlap_start)
    if overlap_end < int(current.start_ticks) + int(current.duration_ticks):
        current, _ = split_note_object(project, track, current, overlap_end)
    if fresh_id:
        current.id = new_id("note")
    return current


def copy_vocal_note_range(project: Project, track_id: str, start_ticks: int, end_ticks: int, *, zero_based: bool = True) -> list[Note]:
    """Copy selected vocal-note content without mutating the project.

    The result preserves gaps and expressive continuation pieces. With `zero_based` the
    range start becomes tick zero, matching arrangement clipboard semantics.
    """
    start, end = _validate_range(start_ticks, end_ticks)
    track = _vocal_track(project, track_id)
    pieces: list[Note] = []
    for note in sorted(track.notes, key=lambda item: (item.start_ticks, item.pitch, item.id)):
        note_end = int(note.start_ticks) + int(note.duration_ticks)
        if note_end <= start or int(note.start_ticks) >= end:
            continue
        piece = vocal_note_piece(project, track, note, start, end, fresh_id=True)
        if zero_based:
            piece.start_ticks = int(piece.start_ticks) - start
        # Clipboard payload is note content only; durable ownership is assigned
        # atomically at the paste destination.
        piece.clip_id = None
        pieces.append(piece)
    return pieces


def _split_vocal_notes_at_range(project: Project, track, start: int, end: int) -> list[Note]:
    result: list[Note] = []
    for note in sorted(track.notes, key=lambda item: (item.start_ticks, item.pitch, item.id)):
        note_start = int(note.start_ticks)
        note_end = note_start + int(note.duration_ticks)
        if note_end <= start or note_start >= end:
            result.append(note)
            continue
        current = note.model_copy(deep=True)
        if start > note_start:
            left, current = split_note_object(project, track, current, start)
            result.append(left)
        if end > int(current.start_ticks) and end < int(current.start_ticks) + int(current.duration_ticks):
            middle, right = split_note_object(project, track, current, end)
            result.extend([middle, right])
        else:
            result.append(current)
    return sorted(result, key=lambda item: (item.start_ticks, item.pitch, item.id))


def split_vocal_note_range(project: Project, track_id: str, start_ticks: int, end_ticks: int) -> dict[str, int]:
    """Split vocal notes at a half-open arrangement range's boundaries without deleting content."""
    start, end = _validate_range(start_ticks, end_ticks)
    track = _vocal_track(project, track_id)
    before = len(track.notes)
    next_notes = _split_vocal_notes_at_range(project, track, start, end)
    next_clips = _split_vocal_clip_objects_at_range(track, start, end)
    _assign_vocal_clip_membership(next_notes, next_clips)
    clips_changed = [(clip.id, clip.start_ticks, clip.duration_ticks) for clip in next_clips] != [(clip.id, clip.start_ticks, clip.duration_ticks) for clip in sorted(track.vocal_clips or [], key=lambda item: (item.start_ticks, item.id))]
    if len(next_notes) == before and not clips_changed:
        return {"vocal_notes_split": 0, "vocal_notes": before}
    track.notes = next_notes
    track.vocal_clips = next_clips
    validate_project(project)
    project.touch()
    return {"vocal_notes_split": len(next_notes) - before, "vocal_notes": len(next_notes)}


def delete_vocal_note_range(project: Project, track_id: str, start_ticks: int, end_ticks: int) -> dict[str, int]:
    """Delete a half-open arrangement range from one vocal track using truthful note-boundary splitting."""
    start, end = _validate_range(start_ticks, end_ticks)
    track = _vocal_track(project, track_id)
    before = len(track.notes)
    split_notes = _split_vocal_notes_at_range(project, track, start, end)
    split_clips = _split_vocal_clip_objects_at_range(track, start, end)
    kept = [note for note in split_notes if int(note.start_ticks) + int(note.duration_ticks) <= start or int(note.start_ticks) >= end]
    kept_clips = [clip for clip in split_clips if int(clip.start_ticks) + int(clip.duration_ticks) <= start or int(clip.start_ticks) >= end]
    removed = len(split_notes) - len(kept)
    clips_changed = [(clip.id, clip.start_ticks, clip.duration_ticks) for clip in kept_clips] != [(clip.id, clip.start_ticks, clip.duration_ticks) for clip in sorted(track.vocal_clips or [], key=lambda item: (item.start_ticks, item.id))]
    if removed or clips_changed:
        kept = sorted(kept, key=lambda item: (item.start_ticks, item.pitch, item.id))
        _assign_vocal_clip_membership(kept, kept_clips)
        track.notes = kept
        track.vocal_clips = kept_clips
        validate_project(project)
        project.touch()
    return {"vocal_notes_removed": removed, "vocal_notes_before": before, "vocal_notes": len(track.notes)}


def move_vocal_note_range(project: Project, track_id: str, start_ticks: int, end_ticks: int, delta_ticks: int) -> dict[str, int]:
    """Split and horizontally move the covered vocal-note portion as one collision-checked group.

    The group is clamped at tick zero like arrangement clips. If the destination would
    overlap unselected notes on the monophonic vocal track, the operation fails loudly
    instead of trimming or overwriting lyric-bearing notes.
    """
    start, end = _validate_range(start_ticks, end_ticks)
    track = _vocal_track(project, track_id)
    split_notes = _split_vocal_notes_at_range(project, track, start, end)
    moving = [note for note in split_notes if int(note.start_ticks) < end and int(note.start_ticks) + int(note.duration_ticks) > start]
    if not moving:
        return {"vocal_notes_moved": 0, "delta_ticks": 0}
    moving_ids = {note.id for note in moving}
    split_clips = _split_vocal_clip_objects_at_range(track, start, end)
    moving_clips = [
        clip for clip in split_clips
        if int(clip.start_ticks) < end and int(clip.start_ticks) + int(clip.duration_ticks) > start
    ]
    moving_clip_ids = {clip.id for clip in moving_clips}
    earliest_start = min(
        [*(int(note.start_ticks) for note in moving), *(int(clip.start_ticks) for clip in moving_clips)]
    )
    allowed_delta = max(int(delta_ticks), -earliest_start)
    candidate: list[Note] = []
    for note in split_notes:
        item = note.model_copy(deep=True)
        if item.id in moving_ids:
            item.start_ticks = max(0, int(item.start_ticks) + allowed_delta)
        candidate.append(item)
    candidate.sort(key=lambda item: (item.start_ticks, item.pitch, item.id))
    for previous, following in zip(candidate, candidate[1:], strict=False):
        if int(following.start_ticks) < int(previous.start_ticks) + int(previous.duration_ticks):
            raise ValueError("vocal range move destination overlaps unselected notes; move or delete the conflicting notes first")

    moved_clips: list[VocalClip] = []
    for clip in split_clips:
        item = clip.model_copy(deep=True)
        if item.id in moving_clip_ids:
            old_start = int(item.start_ticks)
            new_start = max(0, old_start + allowed_delta)
            item.start_ticks = new_start
            _shift_vocal_clip_automation(item, new_start - old_start)
        moved_clips.append(item)
    moving_items = [item for item in candidate if item.id in moving_ids]
    final_clips = _complete_moving_vocal_clip_shells(moved_clips, moving_items, "vocal range move")
    _assign_vocal_clip_membership(candidate, final_clips)
    track.notes = candidate
    track.vocal_clips = final_clips
    validate_project(project)
    project.touch()
    return {"vocal_notes_moved": len(moving), "delta_ticks": allowed_delta}


def _vocal_move_floor(project: Project, track_id: str, start_ticks: int, end_ticks: int) -> int:
    """Return the earliest selected-piece start used for whole-group zero clamping."""
    track = _vocal_track(project, track_id)
    split_notes = _split_vocal_notes_at_range(project, track, start_ticks, end_ticks)
    moving = [note for note in split_notes if int(note.start_ticks) < end_ticks and int(note.start_ticks) + int(note.duration_ticks) > start_ticks]
    split_clips = _split_vocal_clip_objects_at_range(track, start_ticks, end_ticks)
    moving_clips = [
        clip for clip in split_clips
        if int(clip.start_ticks) < end_ticks and int(clip.start_ticks) + int(clip.duration_ticks) > start_ticks
    ]
    starts = [*(int(note.start_ticks) for note in moving), *(int(clip.start_ticks) for clip in moving_clips)]
    return min(starts, default=int(start_ticks))


def move_vocal_note_ranges(project: Project, track_ids: list[str], start_ticks: int, end_ticks: int, delta_ticks: int, track_delta: int = 0) -> dict:
    """Atomically move one half-open vocal range across multiple vocal tracks.

    All tracks are validated on a deep project copy before any real track mutates.
    The requested delta is clamped once against the earliest selected piece across
    the whole multi-track group, matching arrangement group movement semantics.
    """
    if int(track_delta):
        return move_vocal_note_ranges_vertical(project, track_ids, start_ticks, end_ticks, delta_ticks, int(track_delta))
    start, end = _validate_range(start_ticks, end_ticks)
    if not track_ids:
        raise ValueError("multi-vocal range move requires at least one vocal track")
    if len(set(track_ids)) != len(track_ids):
        raise ValueError("multi-vocal range move track ids must be unique")
    for track_id in track_ids:
        _vocal_track(project, track_id)
    floor = min(_vocal_move_floor(project, track_id, start, end) for track_id in track_ids)
    allowed_delta = max(int(delta_ticks), -floor)

    validation_copy = project.model_copy(deep=True)
    track_results = []
    for track_id in track_ids:
        result = move_vocal_note_range(validation_copy, track_id, start, end, allowed_delta)
        track_results.append({"track_id": track_id, **result})

    snapshots = {
        track_id: (
            [note.model_copy(deep=True) for note in project.track(track_id).notes],
            [clip.model_copy(deep=True) for clip in (project.track(track_id).vocal_clips or [])],
        )
        for track_id in track_ids
    }
    try:
        for track_id in track_ids:
            move_vocal_note_range(project, track_id, start, end, allowed_delta)
    except Exception:
        for track_id, (notes, clips) in snapshots.items():
            project.track(track_id).notes = notes
            project.track(track_id).vocal_clips = clips
        validate_project(project)
        raise
    validate_project(project)
    project.touch()
    return {
        "vocal_tracks_moved": sum(1 for item in track_results if int(item.get("vocal_notes_moved", 0)) > 0),
        "vocal_notes_moved": sum(int(item.get("vocal_notes_moved", 0)) for item in track_results),
        "delta_ticks": allowed_delta,
        "tracks": track_results,
    }


def _vocal_lane_positions(project: Project) -> list[int]:
    return [index for index, track in enumerate(project.tracks) if track.type == TrackType.VOCAL and not track.frozen]


def _vertical_vocal_targets(project: Project, track_ids: list[str], track_delta: int) -> tuple[dict[str, str], int]:
    """Map vocal source lanes to target vocal lanes with one group-wide boundary clamp."""
    lanes = _vocal_lane_positions(project)
    positions: list[int] = []
    lane_by_track: dict[str, int] = {}
    for track_id in track_ids:
        track_index = next((index for index, track in enumerate(project.tracks) if track.id == track_id), None)
        if track_index is None or track_index not in lanes:
            raise KeyError(track_id)
        lane_position = lanes.index(track_index)
        positions.append(lane_position)
        lane_by_track[track_id] = lane_position
    if not lanes or not positions:
        return {}, 0
    requested = int(track_delta)
    clamped = max(-min(positions), min(len(lanes) - 1 - max(positions), requested))
    mapping = {
        track_id: project.tracks[lanes[lane_by_track[track_id] + clamped]].id
        for track_id in track_ids
    }
    return mapping, clamped


def move_vocal_note_ranges_vertical(project: Project, track_ids: list[str], start_ticks: int, end_ticks: int, delta_ticks: int, track_delta: int) -> dict:
    """Atomically move one vocal arrangement range horizontally and across vocal lanes.

    Vocal lanes are indexed among vocal tracks only, matching whole-clip lane dragging.
    Durable clip shells covered by the range are split at the same boundaries as their
    notes, then the covered shell pieces move with the notes. BDF Studio explicitly uses
    shell-only splitting here because vocal clips do not store hidden local note data.
    """
    start, end = _validate_range(start_ticks, end_ticks)
    if not track_ids:
        raise ValueError("vertical vocal range move requires at least one vocal track")
    if len(set(track_ids)) != len(track_ids):
        raise ValueError("vertical vocal range move track ids must be unique")
    for track_id in track_ids:
        source = _vocal_track(project, track_id)
        if source.frozen:
            raise ValueError(f"track '{source.name}' is frozen; unfreeze it before editing notes, clips, or effects")
    targets, applied_track_delta = _vertical_vocal_targets(project, track_ids, int(track_delta))
    if applied_track_delta == 0:
        return {**move_vocal_note_ranges(project, track_ids, start, end, delta_ticks), "track_delta": 0}
    floor = min(_vocal_move_floor(project, track_id, start, end) for track_id in track_ids)
    allowed_delta = max(int(delta_ticks), -floor)

    working = project.model_copy(deep=True)
    extracted: list[tuple[str, str, list[Note], list[VocalClip], int]] = []
    lane_remainders: dict[str, list[Note]] = {}
    lane_clip_remainders: dict[str, list[VocalClip]] = {}
    lane_breath_remainders: dict[str, list[Breath]] = {}
    lane_auto_remainders: dict[str, dict[str, list[EnvelopePoint]]] = {}
    extracted_breaths: list[tuple[str, list[Breath]]] = []
    extracted_auto: list[tuple[str, dict[str, list[EnvelopePoint]]]] = []
    for track_id in track_ids:
        source = _vocal_track(working, track_id)
        split_notes = _split_vocal_notes_at_range(working, source, start, end)
        split_clips = _split_vocal_clip_objects_at_range(source, start, end)
        moving = [note for note in split_notes if int(note.start_ticks) < end and int(note.start_ticks) + int(note.duration_ticks) > start]
        moving_ids = {note.id for note in moving}
        moving_clip_ids = {
            clip.id for clip in split_clips
            if int(clip.start_ticks) < end and int(clip.start_ticks) + int(clip.duration_ticks) > start
        }
        lane_remainders[track_id] = [note for note in split_notes if note.id not in moving_ids]
        lane_clip_remainders[track_id] = [clip for clip in split_clips if clip.id not in moving_clip_ids]
        kept_breaths: list[Breath] = []
        moved_breaths: list[Breath] = []
        for breath in source.breaths:
            if start <= int(breath.start_ticks) < end:
                b_copy = breath.model_copy(deep=True)
                b_copy.start_ticks = max(0, int(b_copy.start_ticks) + allowed_delta)
                moved_breaths.append(b_copy)
            else:
                kept_breaths.append(breath.model_copy(deep=True))
        lane_breath_remainders[track_id] = kept_breaths
        extracted_breaths.append((targets[track_id], moved_breaths))
        kept_auto: dict[str, list[EnvelopePoint]] = {}
        moved_auto: dict[str, list[EnvelopePoint]] = {}
        for lane in CLIP_VOCAL_CONTROL_LANES:
            src_pts = list(getattr(source.automation, lane))
            kept_pts: list[EnvelopePoint] = []
            moved_pts: list[EnvelopePoint] = []
            for pt in src_pts:
                if start <= int(pt.ticks) < end:
                    p_copy = pt.model_copy(deep=True)
                    p_copy.ticks = max(0, int(p_copy.ticks) + allowed_delta)
                    moved_pts.append(p_copy)
                else:
                    kept_pts.append(pt.model_copy(deep=True))
            kept_auto[lane] = kept_pts
            moved_auto[lane] = moved_pts
        lane_auto_remainders[track_id] = kept_auto
        extracted_auto.append((targets[track_id], moved_auto))
        moved = []
        for note in moving:
            item = note.model_copy(deep=True)
            item.start_ticks = max(0, int(item.start_ticks) + allowed_delta)
            moved.append(item)
        moved_clips = []
        for clip in split_clips:
            if clip.id not in moving_clip_ids:
                continue
            item = clip.model_copy(deep=True)
            old_start = int(item.start_ticks)
            new_start = max(0, old_start + allowed_delta)
            item.start_ticks = new_start
            _shift_vocal_clip_automation(item, new_start - old_start)
            moved_clips.append(item)
        extracted.append((track_id, targets[track_id], moved, moved_clips, len(moved)))

    moved_by_target: dict[str, list[Note]] = {}
    for _source_track_id, target_track_id, moved, _moved_clips, _count in extracted:
        if moved:
            moved_by_target.setdefault(target_track_id, []).extend(moved)

    target_notes: dict[str, list[Note]] = {}
    target_clips: dict[str, list[VocalClip]] = {}
    for _source_track_id, target_track_id, moved, moved_clips, _count in extracted:
        if not moved and not moved_clips:
            continue
        if target_track_id not in target_notes:
            if target_track_id in lane_remainders:
                base_notes = list(lane_remainders[target_track_id])
                base_clips = [clip.model_copy(deep=True) for clip in lane_clip_remainders.get(target_track_id, [])]
            else:
                target_track = _vocal_track(working, target_track_id)
                base_notes = list(target_track.notes)
                base_clips = [clip.model_copy(deep=True) for clip in (target_track.vocal_clips or [])]
            target_notes[target_track_id] = base_notes
            target_clips[target_track_id] = base_clips
        target_notes[target_track_id].extend(moved)
        target_clips[target_track_id].extend(clip.model_copy(deep=True) for clip in moved_clips)

    for _target_track_id, notes in target_notes.items():
        notes.sort(key=lambda item: (item.start_ticks, item.pitch, item.id))
        for previous, following in zip(notes, notes[1:], strict=False):
            if int(following.start_ticks) < int(previous.start_ticks) + int(previous.duration_ticks):
                raise ValueError("vertical vocal range move destination overlaps existing notes; move or delete the conflicting notes first")

    final_target_clips: dict[str, list[VocalClip]] = {}
    for target_track_id, clips in target_clips.items():
        final_target_clips[target_track_id] = _complete_moving_vocal_clip_shells(
            clips,
            moved_by_target.get(target_track_id, []),
            "vertical vocal range move",
        )

    for source_track_id, remainder in lane_remainders.items():
        if source_track_id not in target_notes:
            source_track = _vocal_track(working, source_track_id)
            remainder_clips = lane_clip_remainders.get(source_track_id, [])
            remainder = sorted(remainder, key=lambda item: (item.start_ticks, item.pitch, item.id))
            _assign_vocal_clip_membership(remainder, remainder_clips)
            source_track.notes = remainder
            source_track.vocal_clips = sorted(remainder_clips, key=lambda item: (item.start_ticks, item.id))
    for target_track_id, notes in target_notes.items():
        target_track = _vocal_track(working, target_track_id)
        clips = final_target_clips[target_track_id]
        _assign_vocal_clip_membership(notes, clips)
        target_track.notes = notes
        target_track.vocal_clips = clips

    for source_track_id, kept_breaths in lane_breath_remainders.items():
        source_track = _vocal_track(working, source_track_id)
        source_track.breaths = sorted(kept_breaths, key=lambda item: (item.start_ticks, item.id))
    for target_track_id, moved_breaths in extracted_breaths:
        if moved_breaths:
            target_track = _vocal_track(working, target_track_id)
            target_track.breaths = sorted([*target_track.breaths, *moved_breaths], key=lambda item: (item.start_ticks, item.id))
    for source_track_id, kept_auto in lane_auto_remainders.items():
        source_track = _vocal_track(working, source_track_id)
        for lane, pts in kept_auto.items():
            setattr(source_track.automation, lane, sorted(pts, key=lambda pt: pt.ticks))
    for target_track_id, moved_auto in extracted_auto:
        target_track = _vocal_track(working, target_track_id)
        for lane, pts in moved_auto.items():
            if not pts:
                continue
            existing_pts = list(getattr(target_track.automation, lane))
            for pt in pts:
                existing_pts = _upsert_automation_point(existing_pts, pt)
            setattr(target_track.automation, lane, existing_pts)

    working.touch()
    validate_project(working)

    working_tracks = {track.id: track for track in working.tracks}
    for track in project.tracks:
        incoming = working_tracks.get(track.id)
        if incoming is not None:
            track.notes = incoming.notes
            track.vocal_clips = incoming.vocal_clips
            track.breaths = incoming.breaths
            track.automation = incoming.automation
    project.updated_at = working.updated_at
    validate_project(project)
    track_results = [
        {
            "track_id": source_track_id,
            "target_track_id": target_track_id,
            "vocal_notes_moved": count,
            "delta_ticks": allowed_delta if count else 0,
        }
        for source_track_id, target_track_id, _moved, _moved_clips, count in extracted
    ]
    return {
        "vocal_tracks_moved": sum(1 for item in track_results if int(item.get("vocal_notes_moved", 0)) > 0),
        "vocal_notes_moved": sum(int(item.get("vocal_notes_moved", 0)) for item in track_results),
        "delta_ticks": allowed_delta,
        "track_delta": applied_track_delta,
        "tracks": track_results,
    }


def set_vocal_clip_disabled(project: Project, track_id: str, clip_id: str, disabled: bool) -> dict:
    """Activate/deactivate one durable vocal clip without deleting its notes."""
    track = _vocal_track(project, track_id)
    clip = next((item for item in track.vocal_clips or [] if item.id == clip_id), None)
    if clip is None:
        raise KeyError(clip_id)
    clip.disabled = bool(disabled)
    validate_project(project)
    project.touch()
    return {"vocal_clip_disabled": bool(disabled), "clip_id": clip_id}


def copy_vocal_clip(project: Project, track_id: str, clip_id: str) -> dict:
    """Copy one durable vocal clip as a zero-based clipboard payload without mutating the project.

    The payload intentionally includes audible Vocal Control from both clip-owned
    storage and legacy/orphan track storage inside the shell; paste re-homes those
    performance points into the new clip. Volume/Pan are track mix automation and
    are not copied. Breath events are still track-level in BDF Studio, so starts inside
    the shell are copied explicitly as zero-based payload items.
    """
    track = _vocal_track(project, track_id)
    clip = next((item for item in track.vocal_clips or [] if item.id == clip_id), None)
    if clip is None:
        raise KeyError(clip_id)
    clip_start = int(clip.start_ticks)
    clip_end = clip_start + int(clip.duration_ticks)

    automation = VocalAutomation()
    for lane in CLIP_VOCAL_CONTROL_LANES:
        copied_points = []
        seen = set()
        for source in (clip.automation, track.automation):
            for point in getattr(source, lane):
                if not (clip_start <= int(point.ticks) <= clip_end):
                    continue
                key = int(point.ticks)
                if key in seen:
                    continue
                seen.add(key)
                item = point.model_copy(deep=True)
                item.ticks = int(item.ticks) - clip_start
                copied_points.append(item)
        setattr(automation, lane, sorted(copied_points, key=lambda point: point.ticks))

    notes = []
    for note in sorted(track.notes, key=lambda item: (item.start_ticks, item.pitch, item.id)):
        if note.clip_id != clip_id:
            continue
        item = note.model_copy(deep=True)
        item.start_ticks = int(item.start_ticks) - clip_start
        item.clip_id = None
        notes.append(item.model_dump(mode="json"))

    breaths = []
    for breath in sorted(track.breaths, key=lambda item: (item.start_ticks, item.id)):
        if clip_start <= int(breath.start_ticks) < clip_end:
            item = breath.model_copy(deep=True)
            item.start_ticks = int(item.start_ticks) - clip_start
            breaths.append(item.model_dump(mode="json"))

    return {
        "version": 1,
        "source_clip_id": clip_id,
        "clip": {
            "name": clip.name,
            "duration_ticks": int(clip.duration_ticks),
            "disabled": bool(clip.disabled),
            "color": clip.color,
            "automation": automation.model_dump(mode="json"),
        },
        "notes": notes,
        "breaths": breaths,
    }


def paste_vocal_clip(project: Project, track_id: str, payload: dict, start_ticks: int) -> dict:
    """Paste a zero-based whole-vocal-clip clipboard payload atomically.

    The pasted shell receives a fresh ID, notes/breaths receive fresh IDs, and
    performance automation becomes clip-owned at absolute arrangement ticks. Any
    overlap with an existing durable shell or note on the target vocal track is
    rejected before mutation because BDF Studio does not define hidden overlap winners.
    """
    _vocal_track(project, track_id)
    working = project.model_copy(deep=True)
    track = working.track(track_id)
    if not isinstance(payload, dict) or not isinstance(payload.get("clip"), dict):
        raise ValueError("vocal clip paste requires a copied clip payload")
    target_start = int(start_ticks)
    if target_start < 0:
        raise ValueError("vocal clip paste position must be non-negative")
    clip_data = dict(payload["clip"])
    clip_data.pop("id", None)
    clip_data["start_ticks"] = target_start
    clip_data["duration_ticks"] = int(clip_data.get("duration_ticks"))
    if clip_data["duration_ticks"] <= 0:
        raise ValueError("vocal clip paste requires a positive clip duration")
    automation_data = dict(clip_data.get("automation") or {})
    shifted_automation = VocalAutomation()
    for lane in CLIP_VOCAL_CONTROL_LANES:
        points = []
        for raw in automation_data.get(lane) or []:
            item = dict(raw)
            item["ticks"] = int(item.get("ticks")) + target_start
            if item["ticks"] < 0:
                raise ValueError("vocal clip paste automation must be non-negative")
            points.append(EnvelopePoint.model_validate(item))
        setattr(shifted_automation, lane, sorted(points, key=lambda point: point.ticks))
    clip_data["automation"] = shifted_automation.model_dump(mode="json")
    clip = VocalClip.model_validate(clip_data)
    clip.id = new_id("vocalclip")
    clip_end = target_start + int(clip.duration_ticks)

    for other in track.vocal_clips or []:
        other_end = int(other.start_ticks) + int(other.duration_ticks)
        if target_start < other_end and clip_end > int(other.start_ticks):
            raise ValueError("vocal clip paste destination overlaps an existing vocal clip")
    for other in track.notes:
        other_end = int(other.start_ticks) + int(other.duration_ticks)
        if target_start < other_end and clip_end > int(other.start_ticks):
            raise ValueError("vocal clip paste destination overlaps existing vocal notes")

    pasted_notes: list[Note] = []
    for raw in payload.get("notes") or []:
        data = dict(raw)
        data.pop("id", None)
        data["start_ticks"] = int(data.get("start_ticks")) + target_start
        data["clip_id"] = clip.id
        note = Note.model_validate(data)
        note.id = new_id("note")
        if note.start_ticks < target_start or int(note.start_ticks) + int(note.duration_ticks) > clip_end:
            raise ValueError("vocal clip paste notes must remain inside the copied clip shell")
        pasted_notes.append(note)
    pasted_notes.sort(key=lambda item: (item.start_ticks, item.pitch, item.id))
    for previous, following in zip(pasted_notes, pasted_notes[1:], strict=False):
        if int(following.start_ticks) < int(previous.start_ticks) + int(previous.duration_ticks):
            raise ValueError("vocal clip clipboard contains overlapping notes")

    pasted_breaths: list[Breath] = []
    for raw in payload.get("breaths") or []:
        data = dict(raw)
        data.pop("id", None)
        data["start_ticks"] = int(data.get("start_ticks")) + target_start
        breath = Breath.model_validate(data)
        breath.id = new_id("br")
        if breath.start_ticks < target_start or breath.start_ticks >= clip_end:
            raise ValueError("vocal clip paste breaths must remain inside the copied clip shell")
        pasted_breaths.append(breath)

    track.vocal_clips = sorted([*(item.model_copy(deep=True) for item in track.vocal_clips or []), clip], key=lambda item: (item.start_ticks, item.id))
    track.notes = sorted([*(item.model_copy(deep=True) for item in track.notes), *pasted_notes], key=lambda item: (item.start_ticks, item.pitch, item.id))
    _assign_vocal_clip_membership(track.notes, track.vocal_clips)
    track.breaths = sorted([*(item.model_copy(deep=True) for item in track.breaths), *pasted_breaths], key=lambda item: (item.start_ticks, item.id))
    validate_project(working)
    working.touch()
    target = project.track(track_id)
    target.notes = track.notes
    target.vocal_clips = track.vocal_clips
    target.breaths = track.breaths
    project.updated_at = working.updated_at
    validate_project(project)
    return {
        "vocal_clip_pasted": 1,
        "clip_id": clip.id,
        "start_ticks": target_start,
        "duration_ticks": int(clip.duration_ticks),
        "vocal_notes_pasted": len(pasted_notes),
        "breaths_pasted": len(pasted_breaths),
    }


def duplicate_vocal_clip(project: Project, track_id: str, clip_id: str, start_ticks: int | None = None) -> dict:
    """Duplicate one durable vocal clip at an explicit position or immediately after its shell."""
    track = _vocal_track(project, track_id)
    clip = next((item for item in track.vocal_clips or [] if item.id == clip_id), None)
    if clip is None:
        raise KeyError(clip_id)
    target = int(clip.start_ticks) + int(clip.duration_ticks) if start_ticks is None else int(start_ticks)
    result = paste_vocal_clip(project, track_id, copy_vocal_clip(project, track_id, clip_id), target)
    result["vocal_clip_duplicated"] = 1
    return result


def delete_vocal_clip(project: Project, track_id: str, clip_id: str) -> dict:
    """Delete one durable vocal clip and the musical/performance content inside its shell."""
    track = _vocal_track(project, track_id)
    clip = next((item for item in track.vocal_clips or [] if item.id == clip_id), None)
    if clip is None:
        raise KeyError(clip_id)
    clip_start = int(clip.start_ticks)
    clip_end = clip_start + int(clip.duration_ticks)
    notes_before = len(track.notes)
    breaths_before = len(track.breaths)
    track.notes = [note for note in track.notes if note.clip_id != clip_id]
    track.vocal_clips = [item for item in track.vocal_clips or [] if item.id != clip_id]
    # Breaths are still track-level in BDF Studio. Because deactivate uses shell-start
    # gating, deletion uses the same explicit boundary rather than leaving audible
    # disembodied breath events behind.
    track.breaths = [breath for breath in track.breaths if not (clip_start <= int(breath.start_ticks) < clip_end)]
    # In valid migrated projects in-shell performance points are already clip-owned.
    # Remove legacy/orphan in-shell points too so deleting the clip cannot leave a
    # hidden performance curve that affects later unrelated content at the same time.
    for lane in CLIP_VOCAL_CONTROL_LANES:
        setattr(track.automation, lane, [point for point in getattr(track.automation, lane) if not (clip_start <= int(point.ticks) < clip_end)])
    validate_project(project)
    project.touch()
    return {
        "vocal_clip_deleted": 1,
        "clip_id": clip_id,
        "vocal_notes_removed": notes_before - len(track.notes),
        "breaths_removed": breaths_before - len(track.breaths),
    }


def _automation_boundary_point(points: list[EnvelopePoint], ticks: int) -> EnvelopePoint | None:
    """Return the exact interpolated automation vertex at one clip boundary."""
    ordered = sorted(points, key=lambda point: point.ticks)
    if not ordered:
        return None
    exact = [point for point in ordered if int(point.ticks) == ticks]
    if exact:
        return exact[-1].model_copy(deep=True)
    from bdf_studio.core.expression import envelope_value
    value = envelope_value(ordered, ticks)
    curve = "linear"
    voiced = None
    absolute_pitch = None
    first = ordered[0]
    last = ordered[-1]
    if ticks < int(first.ticks):
        curve = "step"
        absolute_pitch = first.absolute_pitch
    elif ticks > int(last.ticks):
        voiced = last.voiced
        absolute_pitch = last.absolute_pitch
    else:
        for left, right in zip(ordered, ordered[1:], strict=False):
            if int(left.ticks) < ticks < int(right.ticks):
                curve = left.curve
                voiced = left.voiced
                if left.curve == "step":
                    absolute_pitch = left.absolute_pitch
                elif (left.absolute_pitch is None) != (right.absolute_pitch is None):
                    # Align with vocal_rendering._boundary_attrs and score_range:
                    # fall back to interpolated relative cents on mixed linear segments
                    # instead of blocking clip resize/split.
                    absolute_pitch = None
                elif left.absolute_pitch is not None and right.absolute_pitch is not None:
                    span = max(1e-9, int(right.ticks) - int(left.ticks))
                    ratio = (ticks - int(left.ticks)) / span
                    absolute_pitch = float(left.absolute_pitch) + (float(right.absolute_pitch) - float(left.absolute_pitch)) * ratio
                break
    return EnvelopePoint(ticks=ticks, value=value, curve=curve, voiced=voiced, absolute_pitch=absolute_pitch)


def _upsert_automation_point(points: list[EnvelopePoint], boundary: EnvelopePoint) -> list[EnvelopePoint]:
    """Replace or insert one exact-tick automation vertex."""
    result = [point.model_copy(deep=True) for point in points if int(point.ticks) != int(boundary.ticks)]
    result.append(boundary)
    return sorted(result, key=lambda point: point.ticks)


def _filter_vocal_clip_automation_to_shell(clip: VocalClip) -> None:
    """Clip clip-owned Vocal Control to the current shell, interpolating trimmed boundaries."""
    start = int(clip.start_ticks)
    end = start + int(clip.duration_ticks)
    for lane in VocalAutomation.model_fields:
        points = list(getattr(clip.automation, lane))
        if not points:
            continue
        boundaries: list[EnvelopePoint] = []
        if any(int(point.ticks) < start for point in points):
            boundary = _automation_boundary_point(points, start)
            if boundary is not None:
                boundaries.append(boundary)
        if any(int(point.ticks) > end for point in points):
            boundary = _automation_boundary_point(points, end)
            if boundary is not None:
                boundaries.append(boundary)
        filtered = [point.model_copy(deep=True) for point in points if start <= int(point.ticks) <= end]
        for boundary in boundaries:
            filtered = _upsert_automation_point(filtered, boundary)
        setattr(clip.automation, lane, sorted(filtered, key=lambda point: point.ticks))


def resize_vocal_clip(project: Project, track_id: str, clip_id: str, start_ticks: int, end_ticks: int) -> dict:
    """Resize one durable vocal clip with explicit destructive edge trimming.

    ACE does not document hidden-note trim semantics and BDF Studio vocal clips do not
    store hidden local note data. Shrinking into member notes therefore cuts/removes
    the covered edge truthfully with the shared note splitter; expansion only changes
    shell bounds and is rejected when it would overlap another durable shell.
    """
    track = _vocal_track(project, track_id)
    clip = next((item for item in track.vocal_clips or [] if item.id == clip_id), None)
    if clip is None:
        raise KeyError(clip_id)
    old_start = int(clip.start_ticks)
    old_end = old_start + int(clip.duration_ticks)
    start, end = _validate_range(start_ticks, end_ticks)
    for other in track.vocal_clips or []:
        if other.id == clip_id:
            continue
        other_end = int(other.start_ticks) + int(other.duration_ticks)
        if start < other_end and end > int(other.start_ticks):
            raise ValueError("vocal clip resize destination overlaps an existing vocal clip")
    next_notes: list[Note] = []
    trimmed = 0
    removed = 0
    for note in sorted(track.notes, key=lambda item: (item.start_ticks, item.pitch, item.id)):
        if note.clip_id != clip_id:
            next_notes.append(note.model_copy(deep=True))
            continue
        note_start = int(note.start_ticks)
        note_end = note_start + int(note.duration_ticks)
        if note_end <= start or note_start >= end:
            removed += 1
            continue
        if note_start >= start and note_end <= end:
            next_notes.append(note.model_copy(deep=True))
            continue
        piece = vocal_note_piece(project, track, note, start, end, fresh_id=False)
        piece.clip_id = clip_id
        next_notes.append(piece)
        trimmed += 1
    next_clips: list[VocalClip] = []
    for item in track.vocal_clips or []:
        copied = item.model_copy(deep=True)
        if item.id == clip_id:
            if start != int(item.start_ticks) or (end - start) != int(item.duration_ticks):
                copied.render_path = None
                copied.render_fingerprint = None
                copied.render_revision = 0
                copied.render_preroll_seconds = 0.0
            copied.start_ticks = start
            copied.duration_ticks = end - start
            _filter_vocal_clip_automation_to_shell(copied)
        next_clips.append(copied)
    next_clips = sorted(next_clips, key=lambda item: (item.start_ticks, item.id))
    _validate_vocal_clip_layout(next_clips, "vocal clip resize")
    if start > old_start or end < old_end:
        track.breaths = [
            breath
            for breath in track.breaths
            if not (old_start <= int(breath.start_ticks) < old_end and not (start <= int(breath.start_ticks) < end))
        ]
    track.notes = sorted(next_notes, key=lambda item: (item.start_ticks, item.pitch, item.id))
    track.vocal_clips = next_clips
    validate_project(project)
    project.touch()
    return {"vocal_clip_resized": 1, "vocal_notes_trimmed": trimmed, "vocal_notes_removed": removed, "start_ticks": start, "end_ticks": end}


def split_vocal_clip_at(project: Project, track_id: str, clip_id: str, split_ticks: int) -> dict:
    """Split one durable vocal clip and its note content at one absolute tick.

    This is shell-only clip splitting plus the real lyric/phoneme note splitter;
    BDF Studio does not invent hidden-note trim state that ACE leaves undocumented.
    """
    track = _vocal_track(project, track_id)
    clip = next((item for item in track.vocal_clips or [] if item.id == clip_id), None)
    if clip is None:
        raise KeyError(clip_id)
    split = int(split_ticks)
    clip_start = int(clip.start_ticks)
    clip_end = clip_start + int(clip.duration_ticks)
    if split <= clip_start or split >= clip_end:
        raise ValueError("vocal clip split position must be inside the clip")
    next_notes: list[Note] = []
    split_count = 0
    for note in sorted(track.notes, key=lambda item: (item.start_ticks, item.pitch, item.id)):
        if int(note.start_ticks) < split < int(note.start_ticks) + int(note.duration_ticks):
            left, right = split_note_object(project, track, note.model_copy(deep=True), split)
            next_notes.extend([left, right])
            split_count += 1
        else:
            next_notes.append(note.model_copy(deep=True))
    second = clip.model_copy(deep=True)
    second.id = new_id("vocalclip")
    second.start_ticks = split
    second.duration_ticks = clip_end - split
    second.render_path = None
    second.render_fingerprint = None
    second.render_revision = 0
    second.render_preroll_seconds = 0.0
    _filter_vocal_clip_automation_to_shell(second)
    first = clip.model_copy(deep=True)
    first.duration_ticks = split - clip_start
    first.render_path = None
    first.render_fingerprint = None
    first.render_revision = 0
    first.render_preroll_seconds = 0.0
    _filter_vocal_clip_automation_to_shell(first)
    for lane in CLIP_VOCAL_CONTROL_LANES:
        boundary = _automation_boundary_point(getattr(clip.automation, lane), split)
        if boundary is not None:
            setattr(first.automation, lane, _upsert_automation_point(getattr(first.automation, lane), boundary))
            setattr(second.automation, lane, _upsert_automation_point(getattr(second.automation, lane), boundary))
    clips: list[VocalClip] = []
    for item in track.vocal_clips or []:
        if item.id == clip_id:
            clips.extend([first, second])
        else:
            clips.append(item.model_copy(deep=True))
    clips = sorted(clips, key=lambda item: (item.start_ticks, item.id))
    _validate_vocal_clip_layout(clips, "vocal clip split")
    _assign_vocal_clip_membership(next_notes, clips)
    track.notes = sorted(next_notes, key=lambda item: (item.start_ticks, item.pitch, item.id))
    track.vocal_clips = clips
    validate_project(project)
    project.touch()
    return {"vocal_clip_split": 1, "vocal_notes_split": split_count, "first_clip_id": first.id, "second_clip_id": second.id}


def paste_vocal_notes(project: Project, track_id: str, notes: list[Note], start_ticks: int) -> list[Note]:
    """Paste zero/relative-based vocal notes into a vocal track with explicit overlap rejection."""
    track = _vocal_track(project, track_id)
    if not notes:
        raise ValueError("vocal paste requires at least one note")
    target_start = max(0, int(start_ticks))
    ordered = sorted(notes, key=lambda item: (item.start_ticks, item.pitch, item.id))
    minimum = min(int(note.start_ticks) for note in ordered)
    pasted: list[Note] = []
    for source in ordered:
        item = source.model_copy(deep=True)
        item.id = new_id("note")
        item.clip_id = None
        item.start_ticks = target_start + int(source.start_ticks) - minimum
        if item.start_ticks < 0 or int(item.duration_ticks) <= 0:
            raise ValueError("vocal paste notes must have nonnegative starts and positive durations")
        pasted.append(item)
    existing = sorted(track.notes, key=lambda item: (item.start_ticks, item.pitch, item.id))
    for item in pasted:
        item_end = int(item.start_ticks) + int(item.duration_ticks)
        for other in existing:
            other_end = int(other.start_ticks) + int(other.duration_ticks)
            if int(item.start_ticks) < other_end and item_end > int(other.start_ticks):
                raise ValueError("vocal paste destination overlaps existing notes; move or delete the conflicting notes first")
    combined = sorted(existing + pasted, key=lambda item: (item.start_ticks, item.pitch, item.id))
    for previous, following in zip(combined, combined[1:], strict=False):
        if int(following.start_ticks) < int(previous.start_ticks) + int(previous.duration_ticks):
            raise ValueError("vocal paste destination overlaps existing notes; move or delete the conflicting notes first")
    plan = _vocal_clip_group_plan(track, pasted, "vocal paste")
    track.notes = combined
    _apply_vocal_clip_group_plan(track, pasted, plan)
    validate_project(project)
    project.touch()
    return pasted


def paste_vocal_note_ranges(project: Project, operations: list[dict[str, Any]]) -> dict:
    """Atomically paste relative/zero-based vocal notes into multiple vocal tracks.

    Every lane is pasted on a deep project copy first. Only after all overlap,
    phoneme, and project validations succeed are lane contents copied back, so a
    collision in any track cannot leave earlier tracks mutated.
    """
    if not operations:
        raise ValueError("multi-vocal paste requires at least one operation")
    normalized: list[tuple[str, list[Note], int]] = []
    seen: set[str] = set()
    allowed_operation_fields = {"track_id", "notes", "start_ticks"}
    for operation in operations:
        if not isinstance(operation, dict):
            raise ValueError("each multi-vocal paste operation must be an object")
        unknown_operation_fields = sorted(set(operation) - allowed_operation_fields)
        if unknown_operation_fields:
            raise ValueError("unknown multi-vocal paste operation fields: " + ", ".join(unknown_operation_fields))
        track_id = str(operation.get("track_id") or "")
        if not track_id:
            raise ValueError("multi-vocal paste operations require track_id")
        if track_id in seen:
            raise ValueError("multi-vocal paste track ids must be unique")
        seen.add(track_id)
        raw_notes = operation.get("notes") or []
        notes = coerce_vocal_paste_notes(raw_notes)
        if not notes:
            raise ValueError("multi-vocal paste operations require at least one note per track")
        _vocal_track(project, track_id)
        normalized.append((track_id, notes, int(operation.get("start_ticks"))))

    working = project.model_copy(deep=True)
    track_results = []
    total = 0
    for track_id, notes, start_ticks in normalized:
        pasted = paste_vocal_notes(working, track_id, notes, start_ticks)
        total += len(pasted)
        track_results.append({
            "track_id": track_id,
            "count": len(pasted),
            "notes": [note.model_dump(mode="json") for note in pasted],
        })
    validate_project(working)

    working_tracks = {track.id: track for track in working.tracks}
    for track in project.tracks:
        incoming = working_tracks.get(track.id)
        if incoming is not None:
            track.notes = incoming.notes
            track.vocal_clips = incoming.vocal_clips
    project.updated_at = working.updated_at
    validate_project(project)
    return {
        "vocal_tracks_pasted": len(track_results),
        "vocal_notes_pasted": total,
        "tracks": track_results,
    }

def delete_clip_time_range(project: Project, start_ticks: int, end_ticks: int) -> dict[str, int]:
    """Delete a half-open arrangement time range from audio and MIDI clips."""
    start, end = _validate_range(start_ticks, end_ticks)
    audio_removed = 0
    midi_removed = 0
    audio_split = 0
    midi_split = 0
    for track in project.tracks:
        if track.frozen is not None:
            continue
        next_audio = []
        for clip in track.clips:
            before_end = int(clip.start_ticks) + audio_clip_duration(project, clip)
            pieces = cut_audio_clip_range(project, clip, start, end)
            if not pieces:
                audio_removed += 1
            elif len(pieces) != 1 or pieces[0].start_ticks != clip.start_ticks or pieces[0].duration_ticks != before_end - int(clip.start_ticks):
                if len(pieces) > 1:
                    audio_split += 1
                else:
                    audio_removed += 1
            next_audio.extend(pieces)
        track.clips = sorted(next_audio, key=lambda item: (item.start_ticks, item.id))

        next_midi = []
        for clip in track.midi_clips or []:
            pieces = cut_midi_clip_range(clip, start, end)
            if not pieces:
                midi_removed += 1
            elif len(pieces) != 1 or pieces[0].start_ticks != clip.start_ticks or pieces[0].duration_ticks != clip.duration_ticks:
                if len(pieces) > 1:
                    midi_split += 1
                else:
                    midi_removed += 1
            next_midi.extend(pieces)
        track.midi_clips = sorted(next_midi, key=lambda item: (item.start_ticks, item.id))
    project.touch()
    return {"audio_clips_removed": audio_removed, "midi_clips_removed": midi_removed, "audio_clips_split": audio_split, "midi_clips_split": midi_split}


def split_clip_time_range(project: Project, start_ticks: int, end_ticks: int) -> dict[str, int]:
    """Split out the covered part of intersecting audio and MIDI clips."""
    start, end = _validate_range(start_ticks, end_ticks)
    audio_split = 0
    midi_split = 0
    for track in project.tracks:
        if track.frozen is not None:
            continue
        next_audio = []
        for clip in track.clips:
            pieces = split_audio_clip_range(project, clip, start, end)
            if len(pieces) > 1:
                audio_split += 1
            next_audio.extend(pieces)
        track.clips = sorted(next_audio, key=lambda item: (item.start_ticks, item.id))
        next_midi = []
        for clip in track.midi_clips or []:
            pieces = split_midi_clip_range(clip, start, end)
            if len(pieces) > 1:
                midi_split += 1
            next_midi.extend(pieces)
        track.midi_clips = sorted(next_midi, key=lambda item: (item.start_ticks, item.id))
    project.touch()
    return {"audio_clips_split": audio_split, "midi_clips_split": midi_split}

def _clip_move_floor(project: Project, start_ticks: int, end_ticks: int, track_ids: Iterable[str] | None = None) -> int:
    """Return the earliest selected durable-clip piece start used for group zero clamping."""
    allowed = set(track_ids or [])
    floors = []
    for track in project.tracks:
        if allowed and track.id not in allowed:
            continue
        if track.frozen is not None:
            continue
        for clip in track.clips:
            clip_start = int(clip.start_ticks)
            clip_end = clip_start + audio_clip_duration(project, clip)
            if clip_start < end_ticks and clip_end > start_ticks:
                floors.append(max(clip_start, int(start_ticks)))
        for clip in track.midi_clips or []:
            clip_start = int(clip.start_ticks)
            clip_end = clip_start + int(clip.duration_ticks)
            if clip_start < end_ticks and clip_end > start_ticks:
                floors.append(max(clip_start, int(start_ticks)))
    return min(floors, default=int(start_ticks))


def move_clip_time_range(project: Project, start_ticks: int, end_ticks: int, delta_ticks: int, track_ids: Iterable[str] | None = None) -> dict[str, int]:
    """Split out intersecting clip portions and move them horizontally as one group.

    The group is clamped at tick zero as a whole, matching arrangement clip dragging.
    Vertical/track movement is intentionally not inferred because ACE does not document
    partial-range cross-track behavior.
    """
    start, end = _validate_range(start_ticks, end_ticks)
    delta = int(delta_ticks)
    moved_audio: list[tuple[AudioClip, int]] = []
    moved_midi: list[tuple[MidiClip, int]] = []
    allowed_tracks = set(track_ids or [])

    for track in project.tracks:
        if allowed_tracks and track.id not in allowed_tracks:
            continue
        if track.frozen is not None:
            if allowed_tracks:
                raise ValueError(f"track '{track.name}' is frozen; unfreeze it before editing notes, clips, or effects")
            continue
        next_audio = []
        for clip in track.clips:
            pieces = split_audio_clip_range(project, clip, start, end)
            overlap_start = max(int(clip.start_ticks), start)
            overlap_end = min(int(clip.start_ticks) + audio_clip_duration(project, clip), end)
            if overlap_end > overlap_start:
                selected = next((piece for piece in pieces if int(piece.start_ticks) == overlap_start and audio_clip_duration(project, piece) == overlap_end - overlap_start), None)
                if selected is not None:
                    moved_audio.append((selected, overlap_start))
            next_audio.extend(pieces)
        track.clips = next_audio

        next_midi = []
        for clip in track.midi_clips or []:
            pieces = split_midi_clip_range(clip, start, end)
            overlap_start = max(int(clip.start_ticks), start)
            overlap_end = min(int(clip.start_ticks) + int(clip.duration_ticks), end)
            if overlap_end > overlap_start:
                selected = next((piece for piece in pieces if int(piece.start_ticks) == overlap_start and int(piece.duration_ticks) == overlap_end - overlap_start), None)
                if selected is not None:
                    moved_midi.append((selected, overlap_start))
            next_midi.extend(pieces)
        track.midi_clips = next_midi

    originals = [original for _, original in moved_audio + moved_midi]
    if not originals:
        return {"audio_clips_moved": 0, "midi_clips_moved": 0, "delta_ticks": 0}
    allowed_delta = max(delta, -min(originals))
    for piece, original_start in moved_audio + moved_midi:
        piece.start_ticks = max(0, original_start + allowed_delta)
    for track in project.tracks:
        track.clips = sorted(track.clips, key=lambda item: (item.start_ticks, item.id))
        track.midi_clips = sorted(track.midi_clips or [], key=lambda item: (item.start_ticks, item.id))
    project.touch()
    return {"audio_clips_moved": len(moved_audio), "midi_clips_moved": len(moved_midi), "delta_ticks": allowed_delta}


def move_arrangement_time_range(project: Project, media_track_ids: list[str], vocal_track_ids: list[str], start_ticks: int, end_ticks: int, delta_ticks: int, track_delta: int = 0) -> dict:
    """Atomically move one half-open arrangement range across durable clips and vocal notes.

    The whole edit is performed on a deep project copy and copied back only after
    validation succeeds, so a vocal collision cannot leave audio/MIDI clips moved.
    BDF Studio uses one group-wide zero clamp across every selected lane because ACE
    does not document proprietary mixed-selection clamp internals.
    """
    if int(track_delta):
        return move_arrangement_time_range_vertical(project, media_track_ids, vocal_track_ids, start_ticks, end_ticks, delta_ticks, int(track_delta))
    start, end = _validate_range(start_ticks, end_ticks)
    media_ids = [str(item) for item in media_track_ids]
    vocal_ids = [str(item) for item in vocal_track_ids]
    if not media_ids and not vocal_ids:
        raise ValueError("mixed arrangement range move requires at least one selected track")
    for label, ids in (("media", media_ids), ("vocal", vocal_ids)):
        if len(set(ids)) != len(ids):
            raise ValueError(f"{label} track ids must be unique")
    if set(media_ids) & set(vocal_ids):
        raise ValueError("media and vocal track ids must be disjoint")
    for track_id in media_ids:
        track = project.track(track_id)
        if track.type == TrackType.VOCAL:
            raise ValueError("media arrangement range move tracks must be non-vocal")
        if track.frozen:
            raise ValueError(f"track '{track.name}' is frozen; unfreeze it before editing notes, clips, or effects")
    for track_id in vocal_ids:
        source = _vocal_track(project, track_id)
        if source.frozen:
            raise ValueError(f"track '{source.name}' is frozen; unfreeze it before editing notes, clips, or effects")

    floors = []
    if media_ids:
        floors.append(_clip_move_floor(project, start, end, media_ids))
    if vocal_ids:
        floors.append(min(_vocal_move_floor(project, track_id, start, end) for track_id in vocal_ids))
    allowed_delta = max(int(delta_ticks), -min(floors))

    working = project.model_copy(deep=True)
    media_result = {"audio_clips_moved": 0, "midi_clips_moved": 0}
    vocal_result = {"vocal_tracks_moved": 0, "vocal_notes_moved": 0, "tracks": []}
    if media_ids:
        media_result = move_clip_time_range(working, start, end, allowed_delta, media_ids)
    if vocal_ids:
        vocal_result = move_vocal_note_ranges(working, vocal_ids, start, end, allowed_delta)
    validate_project(working)

    # Preserve object identity for callers holding track references while copying
    # only the editable lane contents back after the fully validated transaction.
    working_tracks = {track.id: track for track in working.tracks}
    for track in project.tracks:
        incoming = working_tracks[track.id]
        track.notes = incoming.notes
        track.vocal_clips = incoming.vocal_clips
        track.clips = incoming.clips
        track.midi_clips = incoming.midi_clips
    project.updated_at = working.updated_at
    validate_project(project)
    return {
        **media_result,
        "vocal_tracks_moved": int(vocal_result.get("vocal_tracks_moved", 0)),
        "vocal_notes_moved": int(vocal_result.get("vocal_notes_moved", 0)),
        "delta_ticks": allowed_delta,
        "vocal_tracks": vocal_result.get("tracks", []),
    }


def _typed_lane_targets(project: Project, track_ids: list[str], types: set[TrackType], track_delta: int, label: str) -> tuple[dict[str, str], int]:
    lanes = [index for index, track in enumerate(project.tracks) if track.type in types and not track.frozen]
    positions: list[int] = []
    lane_by_track: dict[str, int] = {}
    for track_id in track_ids:
        track_index = next((index for index, track in enumerate(project.tracks) if track.id == track_id), None)
        if track_index is None or track_index not in lanes:
            raise ValueError(f"{label} vertical range movement requires compatible destination lanes")
        lane_position = lanes.index(track_index)
        positions.append(lane_position)
        lane_by_track[track_id] = lane_position
    if not lanes or not positions:
        return {}, 0
    clamped = max(-min(positions), min(len(lanes) - 1 - max(positions), int(track_delta)))
    return {track_id: project.tracks[lanes[lane_by_track[track_id] + clamped]].id for track_id in track_ids}, clamped


def _media_range_kinds(project: Project, track, start: int, end: int) -> set[str]:
    kinds: set[str] = set()
    for clip in track.clips:
        if int(clip.start_ticks) < end and int(clip.start_ticks) + audio_clip_duration(project, clip) > start:
            kinds.add("audio")
    for clip in track.midi_clips or []:
        if int(clip.start_ticks) < end and int(clip.start_ticks) + int(clip.duration_ticks) > start:
            kinds.add("midi")
    return kinds


def _extract_media_range_pieces(project: Project, track, start: int, end: int) -> tuple[list[tuple[AudioClip, int]], list[tuple[MidiClip, int]]]:
    """Split one media lane and remove the selected pieces for later target insertion."""
    moved_audio: list[tuple[AudioClip, int]] = []
    moved_midi: list[tuple[MidiClip, int]] = []
    next_audio: list[AudioClip] = []
    for clip in track.clips:
        pieces = split_audio_clip_range(project, clip, start, end)
        overlap_start = max(int(clip.start_ticks), start)
        overlap_end = min(int(clip.start_ticks) + audio_clip_duration(project, clip), end)
        selected = None
        if overlap_end > overlap_start:
            selected = next((piece for piece in pieces if int(piece.start_ticks) == overlap_start and audio_clip_duration(project, piece) == overlap_end - overlap_start), None)
        for piece in pieces:
            if selected is not None and piece is selected:
                moved_audio.append((piece, overlap_start))
            else:
                next_audio.append(piece)
    track.clips = next_audio

    next_midi: list[MidiClip] = []
    for clip in track.midi_clips or []:
        pieces = split_midi_clip_range(clip, start, end)
        overlap_start = max(int(clip.start_ticks), start)
        overlap_end = min(int(clip.start_ticks) + int(clip.duration_ticks), end)
        selected = None
        if overlap_end > overlap_start:
            selected = next((piece for piece in pieces if int(piece.start_ticks) == overlap_start and int(piece.duration_ticks) == overlap_end - overlap_start), None)
        for piece in pieces:
            if selected is not None and piece is selected:
                moved_midi.append((piece, overlap_start))
            else:
                next_midi.append(piece)
    track.midi_clips = next_midi
    return moved_audio, moved_midi


def move_arrangement_time_range_vertical(project: Project, media_track_ids: list[str], vocal_track_ids: list[str], start_ticks: int, end_ticks: int, delta_ticks: int, track_delta: int) -> dict:
    """Atomically move a mixed arrangement range horizontally and across compatible lanes.

    Vertical movement is deliberately type-aware rather than undocumented ACE parity:
    audio pieces move among audio/accompaniment lanes, MIDI pieces among MIDI/AI-instrument
    lanes, and vocal notes among vocal lanes. Each category clamps independently at lane
    boundaries. All source lanes are split/extracted before target insertion so chains of
    lane-to-lane moves cannot falsely collide. Media overlap remains allowed for real
    crossfades; vocal targets remain monophonic and reject collisions loudly.
    """
    start, end = _validate_range(start_ticks, end_ticks)
    media_ids = [str(item) for item in media_track_ids]
    vocal_ids = [str(item) for item in vocal_track_ids]
    if not media_ids and not vocal_ids:
        raise ValueError("vertical arrangement range move requires at least one selected track")
    for label, ids in (("media", media_ids), ("vocal", vocal_ids)):
        if len(set(ids)) != len(ids):
            raise ValueError(f"{label} track ids must be unique")
    if set(media_ids) & set(vocal_ids):
        raise ValueError("media and vocal track ids must be disjoint")
    for track_id in media_ids:
        track = project.track(track_id)
        if track.type == TrackType.VOCAL:
            raise ValueError("media arrangement range move tracks must be non-vocal")
        if track.frozen:
            raise ValueError(f"track '{track.name}' is frozen; unfreeze it before editing notes, clips, or effects")
    for track_id in vocal_ids:
        source = _vocal_track(project, track_id)
        if source.frozen:
            raise ValueError(f"track '{source.name}' is frozen; unfreeze it before editing notes, clips, or effects")

    floors = []
    if media_ids:
        floors.append(_clip_move_floor(project, start, end, media_ids))
    if vocal_ids:
        floors.append(min(_vocal_move_floor(project, track_id, start, end) for track_id in vocal_ids))
    allowed_delta = max(int(delta_ticks), -min(floors))

    audio_sources: list[str] = []
    midi_sources: list[str] = []
    for track_id in media_ids:
        kinds = _media_range_kinds(project, project.track(track_id), start, end)
        if kinds == {"audio", "midi"}:
            raise ValueError("vertical arrangement range movement does not support audio and MIDI pieces from the same source lane; move them in separate lanes")
        if kinds == {"audio"}:
            audio_sources.append(track_id)
        elif kinds == {"midi"}:
            midi_sources.append(track_id)

    audio_targets, applied_audio_delta = _typed_lane_targets(project, audio_sources, {TrackType.AUDIO, TrackType.ACCOMPANIMENT}, int(track_delta), "audio") if audio_sources else ({}, 0)
    midi_targets, applied_midi_delta = _typed_lane_targets(project, midi_sources, {TrackType.MIDI, TrackType.AI_INSTRUMENT}, int(track_delta), "MIDI") if midi_sources else ({}, 0)
    vocal_targets, applied_vocal_delta = _vertical_vocal_targets(project, vocal_ids, int(track_delta)) if vocal_ids else ({}, 0)

    working = project.model_copy(deep=True)
    moved_audio_entries: list[tuple[str, str, AudioClip, int]] = []
    moved_midi_entries: list[tuple[str, str, MidiClip, int]] = []
    for track_id in media_ids:
        source = working.track(track_id)
        moved_audio, moved_midi = _extract_media_range_pieces(working, source, start, end)
        for piece, original_start in moved_audio:
            piece.start_ticks = max(0, original_start + allowed_delta)
            moved_audio_entries.append((track_id, audio_targets.get(track_id, track_id), piece, original_start))
        for piece, original_start in moved_midi:
            piece.start_ticks = max(0, original_start + allowed_delta)
            moved_midi_entries.append((track_id, midi_targets.get(track_id, track_id), piece, original_start))

    vocal_remainders: dict[str, list[Note]] = {}
    vocal_clip_remainders: dict[str, list[VocalClip]] = {}
    vocal_breath_remainders: dict[str, list[Breath]] = {}
    vocal_auto_remainders: dict[str, dict[str, list[EnvelopePoint]]] = {}
    extracted_vocal_breaths: list[tuple[str, list[Breath]]] = []
    extracted_vocal_auto: list[tuple[str, dict[str, list[EnvelopePoint]]]] = []
    extracted_vocal: list[tuple[str, str, list[Note], list[VocalClip], int]] = []
    for track_id in vocal_ids:
        source = _vocal_track(working, track_id)
        split_notes = _split_vocal_notes_at_range(working, source, start, end)
        split_clips = _split_vocal_clip_objects_at_range(source, start, end)
        moving = [note for note in split_notes if int(note.start_ticks) < end and int(note.start_ticks) + int(note.duration_ticks) > start]
        moving_ids = {note.id for note in moving}
        moving_clip_ids = {
            clip.id for clip in split_clips
            if int(clip.start_ticks) < end and int(clip.start_ticks) + int(clip.duration_ticks) > start
        }
        vocal_remainders[track_id] = [note for note in split_notes if note.id not in moving_ids]
        vocal_clip_remainders[track_id] = [clip for clip in split_clips if clip.id not in moving_clip_ids]
        kept_b: list[Breath] = []
        moved_b: list[Breath] = []
        for breath in source.breaths:
            if start <= int(breath.start_ticks) < end:
                b_copy = breath.model_copy(deep=True)
                b_copy.start_ticks = max(0, int(b_copy.start_ticks) + allowed_delta)
                moved_b.append(b_copy)
            else:
                kept_b.append(breath.model_copy(deep=True))
        vocal_breath_remainders[track_id] = kept_b
        extracted_vocal_breaths.append((vocal_targets[track_id], moved_b))
        kept_a: dict[str, list[EnvelopePoint]] = {}
        moved_a: dict[str, list[EnvelopePoint]] = {}
        for lane in CLIP_VOCAL_CONTROL_LANES:
            src_pts = list(getattr(source.automation, lane))
            k_pts: list[EnvelopePoint] = []
            m_pts: list[EnvelopePoint] = []
            for pt in src_pts:
                if start <= int(pt.ticks) < end:
                    p_copy = pt.model_copy(deep=True)
                    p_copy.ticks = max(0, int(p_copy.ticks) + allowed_delta)
                    m_pts.append(p_copy)
                else:
                    k_pts.append(pt.model_copy(deep=True))
            kept_a[lane] = k_pts
            moved_a[lane] = m_pts
        vocal_auto_remainders[track_id] = kept_a
        extracted_vocal_auto.append((vocal_targets[track_id], moved_a))
        moved = []
        for note in moving:
            item = note.model_copy(deep=True)
            item.start_ticks = max(0, int(item.start_ticks) + allowed_delta)
            moved.append(item)
        moved_clips = []
        for clip in split_clips:
            if clip.id not in moving_clip_ids:
                continue
            item = clip.model_copy(deep=True)
            old_start = int(item.start_ticks)
            new_start = max(0, old_start + allowed_delta)
            item.start_ticks = new_start
            _shift_vocal_clip_automation(item, new_start - old_start)
            moved_clips.append(item)
        extracted_vocal.append((track_id, vocal_targets[track_id], moved, moved_clips, len(moved)))

    # Insert media only after every source lane has been split/extracted. Media overlaps
    # are intentional arrangement crossfade material, so no overlap rejection is invented.
    for _source_id, target_id, piece, _original in moved_audio_entries:
        target = working.track(target_id)
        target.clips.append(piece)
    for _source_id, target_id, piece, _original in moved_midi_entries:
        target = working.track(target_id)
        if target.type == TrackType.MIDI:
            strip_ai_instrument_expression_data(piece)
        target.midi_clips = list(target.midi_clips or [])
        target.midi_clips.append(piece)

    moved_by_target: dict[str, list[Note]] = {}
    for _source_id, target_id, moved, _moved_clips, _count in extracted_vocal:
        if moved:
            moved_by_target.setdefault(target_id, []).extend(moved)

    target_notes: dict[str, list[Note]] = {}
    target_clips: dict[str, list[VocalClip]] = {}
    for _source_id, target_id, moved, moved_clips, _count in extracted_vocal:
        if not moved and not moved_clips:
            continue
        if target_id not in target_notes:
            if target_id in vocal_remainders:
                target_notes[target_id] = list(vocal_remainders[target_id])
                target_clips[target_id] = [clip.model_copy(deep=True) for clip in vocal_clip_remainders.get(target_id, [])]
            else:
                target_track = _vocal_track(working, target_id)
                target_notes[target_id] = list(target_track.notes)
                target_clips[target_id] = [clip.model_copy(deep=True) for clip in (target_track.vocal_clips or [])]
        target_notes[target_id].extend(moved)
        target_clips[target_id].extend(clip.model_copy(deep=True) for clip in moved_clips)
    for _target_id, notes in target_notes.items():
        notes.sort(key=lambda item: (item.start_ticks, item.pitch, item.id))
        for previous, following in zip(notes, notes[1:], strict=False):
            if int(following.start_ticks) < int(previous.start_ticks) + int(previous.duration_ticks):
                raise ValueError("vertical arrangement range move destination overlaps existing vocal notes; move or delete the conflicting notes first")

    final_target_clips: dict[str, list[VocalClip]] = {}
    for target_id, clips in target_clips.items():
        final_target_clips[target_id] = _complete_moving_vocal_clip_shells(
            clips,
            moved_by_target.get(target_id, []),
            "vertical arrangement range move",
        )

    for source_id, remainder in vocal_remainders.items():
        if source_id not in target_notes:
            source_track = _vocal_track(working, source_id)
            remainder_clips = sorted(vocal_clip_remainders.get(source_id, []), key=lambda item: (item.start_ticks, item.id))
            sorted_remainder = sorted(remainder, key=lambda item: (item.start_ticks, item.pitch, item.id))
            _assign_vocal_clip_membership(sorted_remainder, remainder_clips)
            source_track.notes = sorted_remainder
            source_track.vocal_clips = remainder_clips
    for target_id, notes in target_notes.items():
        target_track = _vocal_track(working, target_id)
        clips = final_target_clips[target_id]
        _assign_vocal_clip_membership(notes, clips)
        target_track.notes = notes
        target_track.vocal_clips = clips

    for source_id, kept_b in vocal_breath_remainders.items():
        source_track = _vocal_track(working, source_id)
        source_track.breaths = sorted(kept_b, key=lambda item: (item.start_ticks, item.id))
    for target_id, moved_b in extracted_vocal_breaths:
        if moved_b:
            target_track = _vocal_track(working, target_id)
            target_track.breaths = sorted([*target_track.breaths, *moved_b], key=lambda item: (item.start_ticks, item.id))
    for source_id, kept_a in vocal_auto_remainders.items():
        source_track = _vocal_track(working, source_id)
        for lane, pts in kept_a.items():
            setattr(source_track.automation, lane, sorted(pts, key=lambda pt: pt.ticks))
    for target_id, moved_a in extracted_vocal_auto:
        target_track = _vocal_track(working, target_id)
        for lane, pts in moved_a.items():
            if not pts:
                continue
            existing_pts = list(getattr(target_track.automation, lane))
            for pt in pts:
                existing_pts = _upsert_automation_point(existing_pts, pt)
            setattr(target_track.automation, lane, existing_pts)

    for track in working.tracks:
        track.clips = sorted(track.clips, key=lambda item: (item.start_ticks, item.id))
        track.midi_clips = sorted(track.midi_clips or [], key=lambda item: (item.start_ticks, item.id))
    working.touch()
    validate_project(working)

    working_tracks = {track.id: track for track in working.tracks}
    for track in project.tracks:
        incoming = working_tracks[track.id]
        track.notes = incoming.notes
        track.vocal_clips = incoming.vocal_clips
        track.breaths = incoming.breaths
        track.automation = incoming.automation
        track.clips = incoming.clips
        track.midi_clips = incoming.midi_clips
    project.updated_at = working.updated_at
    validate_project(project)

    media_results: dict[str, dict[str, Any]] = {}
    for source_id, target_id, _piece, _original in moved_audio_entries:
        item = media_results.setdefault(source_id, {"track_id": source_id, "target_track_id": target_id, "audio_clips_moved": 0, "midi_clips_moved": 0})
        item["target_track_id"] = target_id
        item["audio_clips_moved"] += 1
    for source_id, target_id, _piece, _original in moved_midi_entries:
        item = media_results.setdefault(source_id, {"track_id": source_id, "target_track_id": target_id, "audio_clips_moved": 0, "midi_clips_moved": 0})
        item["target_track_id"] = target_id
        item["midi_clips_moved"] += 1
    vocal_results = [
        {
            "track_id": source_id,
            "target_track_id": target_id,
            "vocal_notes_moved": count,
            "delta_ticks": allowed_delta if count else 0,
        }
        for source_id, target_id, _moved, _moved_clips, count in extracted_vocal
    ]
    return {
        "audio_clips_moved": len(moved_audio_entries),
        "midi_clips_moved": len(moved_midi_entries),
        "vocal_tracks_moved": sum(1 for item in vocal_results if int(item.get("vocal_notes_moved", 0)) > 0),
        "vocal_notes_moved": sum(int(item.get("vocal_notes_moved", 0)) for item in vocal_results),
        "delta_ticks": allowed_delta,
        "track_delta": int(track_delta),
        "track_deltas": {"audio": applied_audio_delta, "midi": applied_midi_delta, "vocal": applied_vocal_delta},
        "media_tracks": list(media_results.values()),
        "vocal_tracks": vocal_results,
    }


def _fresh_midi_clip_copy(source: MidiClip, start_ticks: int) -> MidiClip:
    clip = source.model_copy(deep=True)
    clip.id = new_id("midiclip")
    clip.start_ticks = max(0, int(start_ticks))
    clip.notes = [note.model_copy(update={"id": new_id("midinote")}) for note in clip.notes]
    clip.controller_curves = {
        key: [point.model_copy(update={"id": new_id("midicc")}) for point in points]
        for key, points in (clip.controller_curves or {}).items()
    }
    return clip


def paste_arrangement_time_range(
    project: Project,
    audio_items: list[dict[str, Any]],
    midi_items: list[dict[str, Any]],
    vocal_items: list[dict[str, Any]],
    cursor_ticks: int,
) -> dict:
    """Atomically paste one copied arrangement part across media and vocal lanes.

    Item positions are relative to the copied range/clipboard origin. The earliest copied
    item lands at the cursor and later items preserve their relative offsets. Media overlap is allowed because BDF Studio supports
    real crossfades; vocal overlap remains invalid and is rejected. All lanes mutate on
    a deep project copy first, so a vocal collision or invalid payload cannot leave
    only audio/MIDI clips pasted.
    """
    cursor = max(0, int(cursor_ticks))
    if not audio_items and not midi_items and not vocal_items:
        raise ValueError("mixed arrangement paste requires audio, MIDI, or vocal clipboard content")

    normalized_audio: list[tuple[str, AudioClip, int]] = []
    normalized_midi: list[tuple[str, MidiClip, int]] = []
    normalized_vocal: list[tuple[str, list[Note], int]] = []
    vocal_targets: set[str] = set()

    for item in audio_items:
        track_id = str(item.get("track_id") or "")
        if not track_id:
            raise ValueError("arrangement paste audio items require track_id")
        track = project.track(track_id)
        if track.type not in (TrackType.AUDIO, TrackType.ACCOMPANIMENT):
            raise ValueError("arrangement paste audio target must be an audio or accompaniment track")
        clip = item.get("clip")
        if not isinstance(clip, AudioClip):
            clip = AudioClip.model_validate(clip)
        relative_start = int(item.get("relative_start", 0))
        if relative_start < 0:
            raise ValueError("arrangement paste relative starts must be nonnegative")
        normalized_audio.append((track_id, clip, relative_start))

    for item in midi_items:
        track_id = str(item.get("track_id") or "")
        if not track_id:
            raise ValueError("arrangement paste MIDI items require track_id")
        track = project.track(track_id)
        if track.type not in (TrackType.MIDI, TrackType.AI_INSTRUMENT):
            raise ValueError("arrangement paste MIDI target must be a MIDI or AI-instrument track")
        clip = item.get("clip")
        if not isinstance(clip, MidiClip):
            clip = MidiClip.model_validate(clip)
        relative_start = int(item.get("relative_start", 0))
        if relative_start < 0:
            raise ValueError("arrangement paste relative starts must be nonnegative")
        normalized_midi.append((track_id, clip, relative_start))

    for item in vocal_items:
        track_id = str(item.get("track_id") or "")
        if not track_id:
            raise ValueError("arrangement paste vocal items require track_id")
        if track_id in vocal_targets:
            raise ValueError("arrangement paste vocal target track ids must be unique")
        vocal_targets.add(track_id)
        _vocal_track(project, track_id)
        raw_notes = item.get("notes") or []
        notes = [note if isinstance(note, Note) else Note.model_validate(note) for note in raw_notes]
        if not notes:
            raise ValueError("arrangement paste vocal items require at least one note")
        relative_start = int(item.get("relative_start", 0))
        if relative_start < 0:
            raise ValueError("arrangement paste relative starts must be nonnegative")
        normalized_vocal.append((track_id, notes, relative_start))

    relative_floor = min(
        [relative_start for _, _, relative_start in normalized_audio]
        + [relative_start for _, _, relative_start in normalized_midi]
        + [relative_start for _, _, relative_start in normalized_vocal]
    )
    working = project.model_copy(deep=True)
    track_results: dict[str, dict[str, Any]] = {}

    def lane_result(track_id: str) -> dict[str, Any]:
        return track_results.setdefault(track_id, {
            "track_id": track_id,
            "audio_clips": [],
            "midi_clips": [],
            "vocal_notes": [],
        })

    audio_total = 0
    for track_id, source, relative_start in normalized_audio:
        track = working.track(track_id)
        clip = source.model_copy(deep=True)
        clip.id = new_id("clip")
        clip.start_ticks = cursor + relative_start - relative_floor
        track.clips.append(clip)
        track.clips.sort(key=lambda entry: (entry.start_ticks, entry.id))
        lane_result(track_id)["audio_clips"].append(clip.model_dump(mode="json"))
        audio_total += 1

    midi_total = 0
    for track_id, source, relative_start in normalized_midi:
        track = working.track(track_id)
        clip = _fresh_midi_clip_copy(source, cursor + relative_start - relative_floor)
        if track.type == TrackType.MIDI:
            strip_ai_instrument_expression_data(clip)
        track.midi_clips = track.midi_clips or []
        track.midi_clips.append(clip)
        track.midi_clips.sort(key=lambda entry: (entry.start_ticks, entry.id))
        lane_result(track_id)["midi_clips"].append(clip.model_dump(mode="json"))
        midi_total += 1

    vocal_total = 0
    for track_id, notes, relative_start in normalized_vocal:
        try:
            pasted = paste_vocal_notes(working, track_id, notes, cursor + relative_start - relative_floor)
        except ValueError as exc:
            if "overlaps existing notes" in str(exc):
                raise ValueError("vocal paste destination overlaps existing notes; move or delete the conflicting notes first") from exc
            raise
        lane_result(track_id)["vocal_notes"] = [note.model_dump(mode="json") for note in pasted]
        vocal_total += len(pasted)

    working.touch()
    validate_project(working)
    working_tracks = {track.id: track for track in working.tracks}
    for track in project.tracks:
        incoming = working_tracks[track.id]
        track.notes = incoming.notes
        track.vocal_clips = incoming.vocal_clips
        track.clips = incoming.clips
        track.midi_clips = incoming.midi_clips
    project.updated_at = working.updated_at
    validate_project(project)
    return {
        "audio_clips_pasted": audio_total,
        "midi_clips_pasted": midi_total,
        "vocal_tracks_pasted": len(normalized_vocal),
        "vocal_notes_pasted": vocal_total,
        "tracks": list(track_results.values()),
    }


def duplicate_arrangement_time_range(project: Project, media_track_ids: list[str], vocal_track_ids: list[str], start_ticks: int, end_ticks: int) -> dict:
    """Atomically duplicate one half-open arrangement range across media and vocal lanes.

    Duplicated pieces are placed immediately after the selected range while preserving
    each piece's position relative to the range start. Vocal lanes reuse the truthful
    copy/paste note splitter and remain monophonic/collision-checked. Durable audio and
    MIDI pieces keep their slice-local content, fades, disabled state, controller curves,
    and receive fresh IDs. All work is validated on a deep copy before any real project
    lane mutates, so a vocal collision cannot leave only media clips duplicated.
    """
    start, end = _validate_range(start_ticks, end_ticks)
    media_ids = [str(item) for item in media_track_ids]
    vocal_ids = [str(item) for item in vocal_track_ids]
    if not media_ids and not vocal_ids:
        raise ValueError("mixed arrangement range duplicate requires at least one selected track")
    for label, ids in (("media", media_ids), ("vocal", vocal_ids)):
        if len(set(ids)) != len(ids):
            raise ValueError(f"{label} track ids must be unique")
    if set(media_ids) & set(vocal_ids):
        raise ValueError("media and vocal track ids must be disjoint")
    for track_id in media_ids:
        track = project.track(track_id)
        if track.type == TrackType.VOCAL:
            raise ValueError("media arrangement range duplicate tracks must be non-vocal")
    for track_id in vocal_ids:
        _vocal_track(project, track_id)

    working = project.model_copy(deep=True)
    track_results: dict[str, dict[str, Any]] = {}

    def lane_result(track_id: str) -> dict[str, Any]:
        return track_results.setdefault(track_id, {
            "track_id": track_id,
            "audio_clips": [],
            "midi_clips": [],
            "vocal_notes": [],
        })

    audio_total = 0
    midi_total = 0
    for track_id in media_ids:
        track = working.track(track_id)
        audio_additions: list[AudioClip] = []
        for clip in list(track.clips):
            clip_start = int(clip.start_ticks)
            clip_end = clip_start + audio_clip_duration(working, clip)
            overlap_start = max(clip_start, start)
            overlap_end = min(clip_end, end)
            if overlap_end <= overlap_start:
                continue
            piece = _audio_piece(working, clip, overlap_start, overlap_end, fresh=True)
            piece.start_ticks = end + (overlap_start - start)
            audio_additions.append(piece)
        if audio_additions:
            track.clips = sorted(track.clips + audio_additions, key=lambda item: (item.start_ticks, item.id))
            lane_result(track_id)["audio_clips"] = [clip.model_dump(mode="json") for clip in audio_additions]
            audio_total += len(audio_additions)

        midi_additions: list[MidiClip] = []
        for clip in list(track.midi_clips or []):
            clip_start = int(clip.start_ticks)
            clip_end = clip_start + int(clip.duration_ticks)
            overlap_start = max(clip_start, start)
            overlap_end = min(clip_end, end)
            if overlap_end <= overlap_start:
                continue
            piece = midi_clip_piece(clip, overlap_start, overlap_end, fresh=True)
            piece.start_ticks = end + (overlap_start - start)
            midi_additions.append(piece)
        if midi_additions:
            track.midi_clips = sorted((track.midi_clips or []) + midi_additions, key=lambda item: (item.start_ticks, item.id))
            lane_result(track_id)["midi_clips"] = [clip.model_dump(mode="json") for clip in midi_additions]
            midi_total += len(midi_additions)

    vocal_total = 0
    vocal_lane_count = 0
    range_delta = end - start
    for track_id in vocal_ids:
        track = working.track(track_id)
        copied = copy_vocal_note_range(working, track_id, start, end, zero_based=True)
        if not copied:
            continue
        source_lane_points: dict[str, list[EnvelopePoint]] = {}
        for lane in AUTOMATION_KEYS:
            collected: list[EnvelopePoint] = []
            owners = (
                [*(clip.automation for clip in (track.vocal_clips or []) if not clip.disabled), track.automation]
                if lane in CLIP_VOCAL_CONTROL_LANES
                else [track.automation, *(clip.automation for clip in (track.vocal_clips or []) if not clip.disabled)]
            )
            for source_owner in owners:
                pts = list(getattr(source_owner, lane))
                if not pts:
                    continue
                for pt in pts:
                    if start <= int(pt.ticks) <= end:
                        collected = _upsert_automation_point(collected, pt.model_copy(deep=True))
                if any(int(pt.ticks) < start for pt in pts) and any(int(pt.ticks) > start for pt in pts):
                    boundary = _automation_boundary_point(pts, start)
                    if boundary is not None:
                        collected = _upsert_automation_point(collected, boundary)
                if any(int(pt.ticks) < end for pt in pts) and any(int(pt.ticks) > end for pt in pts):
                    boundary = _automation_boundary_point(pts, end)
                    if boundary is not None:
                        collected = _upsert_automation_point(collected, boundary)
            if collected:
                source_lane_points[lane] = collected
        source_breaths = [
            breath.model_copy(deep=True)
            for breath in track.breaths
            if start <= int(breath.start_ticks) < end
        ]
        overlap_starts = [
            max(int(note.start_ticks), start)
            for note in track.notes
            if int(note.start_ticks) < end and int(note.start_ticks) + int(note.duration_ticks) > start
        ]
        first_overlap_start = min(overlap_starts, default=start)
        destination_start = end + first_overlap_start - start
        try:
            pasted = paste_vocal_notes(working, track_id, copied, destination_start)
        except ValueError as exc:
            if "overlaps existing notes" in str(exc):
                raise ValueError("vocal duplicate destination overlaps existing notes; move or delete the conflicting notes first") from exc
            raise
        if source_lane_points:
            pasted_clip_ids = {note.clip_id for note in pasted if note.clip_id}
            pasted_clips = [clip for clip in (track.vocal_clips or []) if clip.id in pasted_clip_ids]
            for lane, pts in source_lane_points.items():
                for pt in pts:
                    shifted = pt.model_copy(deep=True)
                    shifted.ticks = int(shifted.ticks) + range_delta
                    if lane in CLIP_VOCAL_CONTROL_LANES:
                        containing = [
                            clip for clip in pasted_clips
                            if int(clip.start_ticks) <= int(shifted.ticks) <= int(clip.start_ticks) + int(clip.duration_ticks)
                        ]
                        owner = containing[-1].automation if containing else track.automation
                    else:
                        owner = track.automation
                    setattr(owner, lane, _upsert_automation_point(list(getattr(owner, lane)), shifted))
        if source_breaths:
            for breath in source_breaths:
                breath.id = new_id("br")
                breath.start_ticks = int(breath.start_ticks) + range_delta
            track.breaths = sorted([*track.breaths, *source_breaths], key=lambda item: (item.start_ticks, item.id))
        lane_result(track_id)["vocal_notes"] = [note.model_dump(mode="json") for note in pasted]
        vocal_total += len(pasted)
        vocal_lane_count += 1

    if not audio_total and not midi_total and not vocal_total:
        raise ValueError("arrangement range duplicate requires overlapping audio, MIDI, or vocal content")
    working.touch()
    validate_project(working)

    working_tracks = {track.id: track for track in working.tracks}
    for track in project.tracks:
        incoming = working_tracks[track.id]
        track.notes = incoming.notes
        track.vocal_clips = incoming.vocal_clips
        track.breaths = incoming.breaths
        track.automation = incoming.automation
        track.clips = incoming.clips
        track.midi_clips = incoming.midi_clips
    project.updated_at = working.updated_at
    validate_project(project)
    return {
        "audio_clips_duplicated": audio_total,
        "midi_clips_duplicated": midi_total,
        "vocal_tracks_duplicated": vocal_lane_count,
        "vocal_notes_duplicated": vocal_total,
        "tracks": list(track_results.values()),
    }


def set_clip_time_range_disabled(project: Project, start_ticks: int, end_ticks: int, disabled: bool = True) -> dict[str, int]:
    """Split out intersecting clip portions and activate/deactivate only those pieces."""
    start, end = _validate_range(start_ticks, end_ticks)
    working = project.model_copy(deep=True)
    audio_changed = 0
    midi_changed = 0
    vocal_changed = 0
    target_disabled = bool(disabled)
    frozen_intersecting: list[str] = []
    for track in working.tracks:
        if track.frozen is not None:
            has_frozen_hit = (
                any(int(clip.start_ticks) < end and int(clip.start_ticks) + audio_clip_duration(working, clip) > start for clip in track.clips)
                or any(int(clip.start_ticks) < end and int(clip.start_ticks) + int(clip.duration_ticks) > start for clip in (track.midi_clips or []))
                or any(int(vclip.start_ticks) < end and int(vclip.start_ticks) + int(vclip.duration_ticks) > start for vclip in (track.vocal_clips or []))
                or (int(track.frozen.duration_ticks) > 0 and 0 < end and int(track.frozen.duration_ticks) > start)
            )
            if has_frozen_hit:
                frozen_intersecting.append(track.name)
            continue
        next_audio = []
        for clip in track.clips:
            pieces = split_audio_clip_range(working, clip, start, end)
            overlap_start = max(int(clip.start_ticks), start)
            overlap_end = min(int(clip.start_ticks) + audio_clip_duration(working, clip), end)
            if overlap_end > overlap_start:
                selected = next((piece for piece in pieces if int(piece.start_ticks) == overlap_start and audio_clip_duration(working, piece) == overlap_end - overlap_start), None)
                if selected is not None:
                    selected.disabled = target_disabled
                    audio_changed += 1
            next_audio.extend(pieces)
        track.clips = sorted(next_audio, key=lambda item: (item.start_ticks, item.id))

        next_midi = []
        for clip in track.midi_clips or []:
            pieces = split_midi_clip_range(clip, start, end)
            overlap_start = max(int(clip.start_ticks), start)
            overlap_end = min(int(clip.start_ticks) + int(clip.duration_ticks), end)
            if overlap_end > overlap_start:
                selected = next((piece for piece in pieces if int(piece.start_ticks) == overlap_start and int(piece.duration_ticks) == overlap_end - overlap_start), None)
                if selected is not None:
                    selected.disabled = target_disabled
                    midi_changed += 1
            next_midi.extend(pieces)
        track.midi_clips = sorted(next_midi, key=lambda item: (item.start_ticks, item.id))

        if track.type == TrackType.VOCAL and track.vocal_clips:
            intersects_vocal = any(
                int(vclip.start_ticks) < end and int(vclip.start_ticks) + int(vclip.duration_ticks) > start
                for vclip in track.vocal_clips
            )
            if intersects_vocal:
                track.notes = _split_vocal_notes_at_range(working, track, start, end)
                pieces = _split_vocal_clip_objects_at_range(track, start, end)
                _assign_vocal_clip_membership(track.notes, pieces)
                for piece in pieces:
                    p_start = int(piece.start_ticks)
                    p_end = p_start + int(piece.duration_ticks)
                    if p_start >= start and p_end <= end:
                        piece.disabled = target_disabled
                        vocal_changed += 1
                track.vocal_clips = pieces
    if audio_changed == 0 and midi_changed == 0 and vocal_changed == 0 and frozen_intersecting:
        raise FrozenTrackLockError(f'track "{frozen_intersecting[0]}" is frozen; unfreeze it before editing clips')
    validate_project(working)
    working.touch()
    working_tracks = {track.id: track for track in working.tracks}
    for track in project.tracks:
        incoming = working_tracks.get(track.id)
        if incoming is None:
            continue
        track.clips = incoming.clips
        track.midi_clips = incoming.midi_clips
        track.notes = incoming.notes
        track.vocal_clips = incoming.vocal_clips
    project.updated_at = working.updated_at
    return {
        "audio_clips_changed": audio_changed,
        "midi_clips_changed": midi_changed,
        "vocal_clips_changed": vocal_changed,
        "disabled": target_disabled,
    }
