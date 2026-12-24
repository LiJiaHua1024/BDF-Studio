"""Contributing-source snapshot and atomic replacement for Music Enhancer placement.

Enhancement input is the exact master mixture of everything audible inside the
selection. Replacing the original selection therefore must remove exactly the
content that contributed to that mixture — no more (muted/disabled content is
never touched) and no less (leftover contributors would double against the
enhanced mixture). The generation-time snapshot records id-level contributors;
commit re-validates an exact match so arrangement drift rejects loudly instead
of deleting the wrong content.
"""

from __future__ import annotations

from pathlib import Path

from bdf_studio.core.audio import read_audio
from bdf_studio.core.chords import validate_chord_track
from bdf_studio.core.editing import validate_project
from bdf_studio.core.models import AudioClip, Project, clear_orphaned_media_render_path, new_id
from bdf_studio.core.partial_clips import (
    cut_audio_clip_range,
    cut_midi_clip_range,
    delete_vocal_note_range,
)
from bdf_studio.exporters.master import audible_tracks, embedded_video_audio_audible


def _overlap(start_ticks: int, end_ticks: int, item_start: int, item_duration: int) -> bool:
    return int(item_start) < int(end_ticks) and int(item_start) + int(item_duration) > int(start_ticks)


def _chord_clip_overlaps(clip, start: int, end: int) -> bool:
    total = int(clip.duration_ticks) * (1 + int(clip.loop_count))
    return _overlap(start, end, int(clip.start_ticks), total)


def _resolved_audio_clip_duration_ticks(project: Project, clip: AudioClip) -> int:
    """Resolve explicit or open-ended audio clip duration matching master mix rendering."""
    if clip.duration_ticks is not None:
        return max(0, int(clip.duration_ticks))
    raw_path = Path(clip.path)
    path = raw_path if raw_path.is_absolute() else Path.cwd() / raw_path
    if not path.exists():
        raise ValueError(f"cannot measure duration of unreadable open-ended audio clip: {path.name}")
    total_seconds = 0.0
    try:
        import soundfile as sf

        info = sf.info(str(path))
        if info.samplerate > 0 and info.frames > 0:
            total_seconds = float(info.frames) / float(info.samplerate)
    except Exception:
        try:
            data, sample_rate = read_audio(path)
            if sample_rate > 0 and len(data) > 0:
                total_seconds = float(len(data)) / float(sample_rate)
        except Exception as exc:
            raise ValueError(f"cannot measure duration of unreadable open-ended audio clip: {path.name}") from exc
    if total_seconds <= 0.0:
        raise ValueError(f"cannot measure duration of unreadable open-ended audio clip: {path.name}")
    start_ticks = int(clip.start_ticks)
    offset_ticks = int(clip.offset_ticks or 0)
    source_offset_seconds = project.seconds_between_ticks(start_ticks - offset_ticks, start_ticks)
    remaining_seconds = max(0.0, total_seconds - source_offset_seconds)
    if remaining_seconds <= 0.0:
        return 0
    return max(1, int(project.seconds_to_ticks_from(start_ticks, remaining_seconds)))


def snapshot_contributing_sources(project: Project, start_ticks: int, end_ticks: int) -> dict:
    """Record exactly which audible sources inside the range would feed the mixture."""
    start = int(start_ticks)
    end = int(end_ticks)
    if end <= start:
        raise ValueError("enhancement replacement range end must be greater than start")
    audio_clip_ids: list[str] = []
    midi_clip_ids: list[str] = []
    vocal_notes: dict[str, list[str]] = {}
    vocal_breaths: dict[str, list[str]] = {}
    frozen_track_ids: list[str] = []
    for track in audible_tracks(project):
        if getattr(track, "frozen", None) is not None and track.frozen.audio_clip_id:
            frozen_track_ids.append(track.id)
            continue
        for clip in track.clips:
            if clip.disabled:
                continue
            duration = _resolved_audio_clip_duration_ticks(project, clip)
            if duration <= 0:
                continue
            if _overlap(start, end, int(clip.start_ticks), duration):
                audio_clip_ids.append(clip.id)
        for clip in track.midi_clips or []:
            if clip.disabled:
                continue
            if _overlap(start, end, int(clip.start_ticks), int(clip.duration_ticks)):
                midi_clip_ids.append(clip.id)
        if track.type == "vocal":
            overlapping = [note.id for note in track.active_vocal_notes() if _overlap(start, end, int(note.start_ticks), int(note.duration_ticks))]
            if overlapping:
                vocal_notes[track.id] = sorted(overlapping)
            overlapping_breaths = [breath.id for breath in track.active_breaths() if _overlap(start, end, int(breath.start_ticks), int(breath.duration_ticks))]
            if overlapping_breaths:
                vocal_breaths[track.id] = sorted(overlapping_breaths)
    chord_clip_ids: list[str] = []
    chord_looped_clip_ids: list[str] = []
    if not project.chord_track.mute:
        for clip in project.chord_track.clips or []:
            if not _chord_clip_overlaps(clip, start, end):
                continue
            chord_clip_ids.append(clip.id)
            if int(clip.loop_count) > 0:
                chord_looped_clip_ids.append(clip.id)
    video_audio = False
    state = project.video_track
    if embedded_video_audio_audible(project) and state.clip is not None:
        video_audio = _overlap(start, end, int(state.clip.start_ticks), int(state.clip.duration_ticks))
    return {
        "range_start_ticks": start,
        "range_end_ticks": end,
        "audio_clip_ids": sorted(audio_clip_ids),
        "midi_clip_ids": sorted(midi_clip_ids),
        "vocal_notes": vocal_notes,
        "vocal_breaths": vocal_breaths,
        "chord_clip_ids": sorted(chord_clip_ids),
        "chord_looped_clip_ids": sorted(chord_looped_clip_ids),
        "video_audio": bool(video_audio),
        "frozen_track_ids": sorted(frozen_track_ids),
    }


def snapshots_equal(first: dict, second: dict) -> bool:
    keys = ("audio_clip_ids", "midi_clip_ids", "chord_clip_ids", "chord_looped_clip_ids", "video_audio", "frozen_track_ids")
    dict_keys = ("vocal_notes", "vocal_breaths")
    return all(first.get(key) == second.get(key) for key in keys) and all(
        (first.get(key) or {}) == (second.get(key) or {}) for key in dict_keys
    )


def validate_replacement_snapshot(project: Project, snapshot: dict) -> None:
    """Reject replacement loudly unless current contributors exactly match the snapshot."""
    if not isinstance(snapshot, dict) or snapshot.get("range_start_ticks") is None or snapshot.get("range_end_ticks") is None:
        raise ValueError("enhancement job carries no replacement source snapshot")
    if snapshot.get("video_audio"):
        raise ValueError("the selection contains audible embedded video audio; replacement of video sound is outside this workflow — detach/bounce it first or place on a new track")
    if snapshot.get("frozen_track_ids"):
        raise ValueError("the selection contains frozen tracks; unfreeze them before replacement or place the enhancement on a new track")
    if snapshot.get("chord_looped_clip_ids"):
        raise ValueError("the selection intersects looped chord clips, whose repetitions cannot be partially replaced; adjust the selection outside the loop or place the enhancement on a new track")
    current = snapshot_contributing_sources(project, int(snapshot["range_start_ticks"]), int(snapshot["range_end_ticks"]))
    if not snapshots_equal(current, snapshot):
        raise ValueError("the arrangement inside the selection changed since this enhancement was generated; regenerate the enhancement or place it on a new comparison track")


def _subtract_chord_range(project: Project, start: int, end: int, chord_clip_ids: set[str]) -> int:
    """Subtract the half-open range from non-looped chord events with exact boundary trimming.

    Events entirely inside disappear. Boundary-crossing events keep only their
    out-of-range part; the piece after the range necessarily re-articulates at
    the range end because the event model has no continuation concept. That is
    a documented bounded approximation of sustain, never hidden.
    """
    cut = 0
    next_clips = []
    for clip in project.chord_track.clips or []:
        if clip.id not in chord_clip_ids:
            next_clips.append(clip)
            continue
        clip_start = int(clip.start_ticks)
        next_events = []
        used_ids = {event.id for event in clip.chords}
        for event in clip.chords:
            absolute = clip_start + int(event.start_ticks)
            event_end = absolute + int(event.duration_ticks)
            overlap_start = max(absolute, start)
            overlap_end = min(event_end, end)
            if overlap_end <= overlap_start:
                next_events.append(event)
                continue
            cut += 1
            if absolute < start:
                before = event.model_copy(deep=True)
                before.duration_ticks = int(start - absolute)
                next_events.append(before)
            if event_end > end:
                after = event.model_copy(deep=True)
                tail_id = f"{event.id}-tail"
                after.id = new_id("chord") if tail_id in used_ids else tail_id
                used_ids.add(after.id)
                after.start_ticks = int(end - clip_start)
                after.duration_ticks = int(event_end - end)
                next_events.append(after)
        if next_events:
            clip.chords = sorted(next_events, key=lambda item: (item.start_ticks, item.id))
            next_clips.append(clip)
    project.chord_track.clips = next_clips
    return cut


def _subtract_vocal_breaths(track, breath_ids: set[str], start: int, end: int) -> int:
    """Remove or trim snapshotted vocal breath events inside the half-open range."""
    if not breath_ids or not track.breaths:
        return 0
    cut = 0
    next_breaths = []
    for breath in track.breaths:
        if breath.id not in breath_ids:
            next_breaths.append(breath)
            continue
        b_start = int(breath.start_ticks)
        b_end = b_start + int(breath.duration_ticks)
        if b_end <= start or b_start >= end:
            next_breaths.append(breath)
            continue
        cut += 1
        kept_prefix = False
        if b_start < start:
            prefix = breath.model_copy(deep=True)
            prefix.duration_ticks = int(start - b_start)
            next_breaths.append(prefix)
            kept_prefix = True
        if b_end > end:
            tail = breath.model_copy(deep=True)
            if kept_prefix:
                tail.id = new_id("br")
            tail.start_ticks = int(end)
            tail.duration_ticks = int(b_end - end)
            next_breaths.append(tail)
    track.breaths = sorted(next_breaths, key=lambda item: (item.start_ticks, item.id))
    return cut


def apply_enhancement_replacement(project: Project, snapshot: dict) -> dict:
    """Delete exactly the snapshotted in-range contributors. Caller must validate first."""
    working = project.model_copy(deep=True)
    start = int(snapshot["range_start_ticks"])
    end = int(snapshot["range_end_ticks"])
    audio_ids = set(snapshot.get("audio_clip_ids") or [])
    midi_ids = set(snapshot.get("midi_clip_ids") or [])
    min_sliver_ticks = max(96, int(working.seconds_to_ticks(0.15)))
    declick_start_ticks = max(1, int(round(working.seconds_to_ticks_from(start, 0.005))))
    declick_end_ticks = max(1, int(round(working.seconds_to_ticks_from(end, 0.005))))
    invalidated_track_ids: set[str] = set()
    for track in working.tracks:
        next_audio = []
        removed_audio_paths: list[str] = []
        for clip in track.clips:
            if clip.id in audio_ids:
                removed_audio_paths.append(clip.path)
                orig_duration = max(1, _resolved_audio_clip_duration_ticks(working, clip))
                clip_start = int(clip.start_ticks)
                clip_end = clip_start + orig_duration
                overlap_ticks = max(0, min(clip_end, end) - max(clip_start, start))
                cut_source = clip if clip.duration_ticks is not None else clip.model_copy(update={"duration_ticks": orig_duration})
                fragments = cut_audio_clip_range(working, cut_source, start, end)
                if overlap_ticks * 10 >= orig_duration * 9:
                    fragments = [frag for frag in fragments if int(frag.duration_ticks) >= min_sliver_ticks]
                for frag in fragments:
                    frag_dur = max(1, int(frag.duration_ticks or 1))
                    frag_start = int(frag.start_ticks)
                    frag_end = frag_start + frag_dur
                    if frag_start == end and frag_start > clip_start and int(frag.fade_in_ticks or 0) == 0:
                        frag.fade_in_ticks = min(declick_end_ticks, max(1, frag_dur // 2))
                    if frag_end == start and clip_end > start and int(frag.fade_out_ticks or 0) == 0:
                        frag.fade_out_ticks = min(declick_start_ticks, max(1, frag_dur // 2))
                next_audio.extend(fragments)
            else:
                next_audio.append(clip)
        track.clips = sorted(next_audio, key=lambda item: (item.start_ticks, item.id))
        if removed_audio_paths:
            clear_orphaned_media_render_path(track, removed_audio_paths)
        next_midi = []
        midi_modified = False
        for clip in track.midi_clips or []:
            if clip.id in midi_ids:
                midi_modified = True
                next_midi.extend(cut_midi_clip_range(clip, start, end))
            else:
                next_midi.append(clip)
        track.midi_clips = sorted(next_midi, key=lambda item: (item.start_ticks, item.id))
        if midi_modified:
            invalidated_track_ids.add(track.id)
    vocal_removed = 0
    for track_id in sorted((snapshot.get("vocal_notes") or {}).keys()):
        track = working.track(track_id)
        disabled_clips = [c.model_copy(deep=True) for c in (track.vocal_clips or []) if c.disabled]
        disabled_clip_ids = {c.id for c in disabled_clips}
        disabled_notes = [n.model_copy(deep=True) for n in track.notes if n.clip_id in disabled_clip_ids]
        if disabled_clips or disabled_notes:
            track.vocal_clips = [c for c in (track.vocal_clips or []) if not c.disabled]
            track.notes = [n for n in track.notes if n.clip_id not in disabled_clip_ids]
        overlapping_vclips = [
            vclip
            for vclip in (track.vocal_clips or [])
            if not vclip.disabled and _overlap(start, end, int(vclip.start_ticks), max(1, int(vclip.duration_ticks or 0)))
        ]
        try:
            result = delete_vocal_note_range(working, track_id, start, end)
            removed_count = int(result.get("vocal_notes_removed") or 0)
            vocal_removed += removed_count
            if removed_count > 0:
                invalidated_track_ids.add(track.id)
                affected_ids = {vclip.id for vclip in overlapping_vclips}
                for vclip in track.vocal_clips or []:
                    if not vclip.disabled and (
                        vclip.id in affected_ids
                        or _overlap(start, end, int(vclip.start_ticks), max(1, int(vclip.duration_ticks or 0)))
                    ):
                        vclip.render_path = None
                        vclip.render_revision = 0
                        vclip.render_fingerprint = None
                        vclip.render_preroll_seconds = 0.0
        finally:
            if disabled_clips or disabled_notes:
                track.vocal_clips = sorted([*(track.vocal_clips or []), *disabled_clips], key=lambda item: (item.start_ticks, item.id))
                track.notes = sorted([*track.notes, *disabled_notes], key=lambda item: (item.start_ticks, item.pitch, item.id))
    breaths_removed = 0
    for track_id, breath_ids in sorted((snapshot.get("vocal_breaths") or {}).items()):
        track = working.track(track_id)
        removed_breaths = _subtract_vocal_breaths(track, set(breath_ids or []), start, end)
        breaths_removed += removed_breaths
        if removed_breaths > 0:
            invalidated_track_ids.add(track.id)
            for vclip in track.vocal_clips or []:
                if not vclip.disabled and _overlap(start, end, int(vclip.start_ticks), max(1, int(vclip.duration_ticks or 0))):
                    vclip.render_path = None
                    vclip.render_revision = 0
                    vclip.render_fingerprint = None
                    vclip.render_preroll_seconds = 0.0
    for track_id in invalidated_track_ids:
        track = working.track(track_id)
        track.render_path = None
        track.render_fingerprint = None
    chord_cut = _subtract_chord_range(working, start, end, set(snapshot.get("chord_clip_ids") or []))
    validate_project(working)
    validate_chord_track(working)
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
        track.breaths = incoming.breaths
        track.render_path = incoming.render_path
        track.render_fingerprint = incoming.render_fingerprint
    project.chord_track.clips = working.chord_track.clips
    project.updated_at = working.updated_at
    return {
        "audio_clips_cut": len(audio_ids),
        "midi_clips_cut": len(midi_ids),
        "vocal_notes_removed": vocal_removed,
        "vocal_breaths_removed": breaths_removed,
        "chord_events_cut": chord_cut,
    }
