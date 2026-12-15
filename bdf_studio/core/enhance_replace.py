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

from bdf_studio.core.editing import validate_project
from bdf_studio.core.models import Project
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


def snapshot_contributing_sources(project: Project, start_ticks: int, end_ticks: int) -> dict:
    """Record exactly which audible sources inside the range would feed the mixture."""
    start = int(start_ticks)
    end = int(end_ticks)
    if end <= start:
        raise ValueError("enhancement replacement range end must be greater than start")
    audio_clip_ids: list[str] = []
    midi_clip_ids: list[str] = []
    vocal_notes: dict[str, list[str]] = {}
    frozen_track_ids: list[str] = []
    for track in audible_tracks(project):
        if getattr(track, "frozen", None) is not None and track.frozen.audio_clip_id:
            frozen_track_ids.append(track.id)
            continue
        for clip in track.clips:
            duration = int(clip.duration_ticks or 0)
            if clip.disabled or not duration:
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
        "chord_clip_ids": sorted(chord_clip_ids),
        "chord_looped_clip_ids": sorted(chord_looped_clip_ids),
        "video_audio": bool(video_audio),
        "frozen_track_ids": sorted(frozen_track_ids),
    }


def snapshots_equal(first: dict, second: dict) -> bool:
    keys = ("audio_clip_ids", "midi_clip_ids", "vocal_notes", "chord_clip_ids", "chord_looped_clip_ids", "video_audio", "frozen_track_ids")
    return all(first.get(key) == second.get(key) for key in keys)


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
    for clip in project.chord_track.clips or []:
        if clip.id not in chord_clip_ids:
            continue
        clip_start = int(clip.start_ticks)
        next_events = []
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
                after.id = f"{event.id}-tail"
                after.start_ticks = int(end - clip_start)
                after.duration_ticks = int(event_end - end)
                next_events.append(after)
        clip.chords = sorted(next_events, key=lambda item: (item.start_ticks, item.id))
    return cut


def apply_enhancement_replacement(project: Project, snapshot: dict) -> dict:
    """Delete exactly the snapshotted in-range contributors. Caller must validate first."""
    start = int(snapshot["range_start_ticks"])
    end = int(snapshot["range_end_ticks"])
    audio_ids = set(snapshot.get("audio_clip_ids") or [])
    midi_ids = set(snapshot.get("midi_clip_ids") or [])
    min_sliver_ticks = max(96, int(project.seconds_to_ticks(0.15)))
    for track in project.tracks:
        next_audio = []
        for clip in track.clips:
            if clip.id in audio_ids:
                raw_dur_ticks = clip.duration_ticks
                if raw_dur_ticks is None:
                    try:
                        import soundfile as sf

                        info = sf.info(str(clip.path))
                        sec = max(0.0, info.frames / float(max(1, info.samplerate)))
                        raw_dur_ticks = max(1, int(project.seconds_to_ticks_from(int(clip.start_ticks), sec)))
                    except Exception:
                        raw_dur_ticks = 1
                orig_duration = max(1, int(raw_dur_ticks))
                clip_start = int(clip.start_ticks)
                clip_end = clip_start + orig_duration
                overlap_ticks = max(0, min(clip_end, end) - max(clip_start, start))
                fragments = cut_audio_clip_range(project, clip, start, end)
                if overlap_ticks * 10 >= orig_duration * 9:
                    fragments = [frag for frag in fragments if int(frag.duration_ticks) >= min_sliver_ticks]
                next_audio.extend(fragments)
            else:
                next_audio.append(clip)
        track.clips = sorted(next_audio, key=lambda item: (item.start_ticks, item.id))
        next_midi = []
        for clip in track.midi_clips or []:
            if clip.id in midi_ids:
                next_midi.extend(cut_midi_clip_range(clip, start, end))
            else:
                next_midi.append(clip)
        track.midi_clips = sorted(next_midi, key=lambda item: (item.start_ticks, item.id))
    vocal_removed = 0
    for track_id in sorted((snapshot.get("vocal_notes") or {}).keys()):
        result = delete_vocal_note_range(project, track_id, start, end)
        vocal_removed += int(result.get("vocal_notes_removed") or 0)
    chord_cut = _subtract_chord_range(project, start, end, set(snapshot.get("chord_clip_ids") or []))
    validate_project(project)
    project.touch()
    return {
        "audio_clips_cut": len(audio_ids),
        "midi_clips_cut": len(midi_ids),
        "vocal_notes_removed": vocal_removed,
        "chord_events_cut": chord_cut,
    }
