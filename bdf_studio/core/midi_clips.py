"""Validated non-source/General MIDI clip editing operations."""
from __future__ import annotations

import math
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any, Literal

from bdf_studio.core.models import (
    MidiClip,
    MidiControlPoint,
    MidiNote,
    Project,
    Track,
    TrackType,
    new_id,
)
from bdf_studio.core.payload_validation import validate_payload_object_fields


def normalize_controller_key(key: str) -> str:
    key = str(key or "").strip()
    if key in {"pitch_bend", "vibrato", "brightness", "volume", "attack"}:
        return key
    if key.startswith("cc") and key[2:].isdigit() and 0 <= int(key[2:]) <= 127:
        return f"cc{int(key[2:])}"
    raise ValueError(f"unsupported MIDI controller curve key: {key}")


def controller_default_value(key: str) -> float:
    return 0.0


def control_value_at(points: Iterable[MidiControlPoint], tick: float, key: str) -> float:
    ordered = sorted(points, key=lambda item: (item.tick, item.id))
    if not ordered:
        return controller_default_value(key)
    if tick <= ordered[0].tick:
        return float(ordered[0].value)
    if tick >= ordered[-1].tick:
        return float(ordered[-1].value)
    before = ordered[0]
    after = ordered[-1]
    for point in ordered:
        if point.tick <= tick:
            before = point
        if point.tick >= tick:
            after = point
            break
    if after.tick == before.tick:
        return float(after.value)
    progress = (tick - before.tick) / (after.tick - before.tick)
    return float(before.value + (after.value - before.value) * progress)


def clone_controller_curves(curves: dict[str, list[MidiControlPoint]], *, fresh_ids: bool = True) -> dict[str, list[MidiControlPoint]]:
    cloned: dict[str, list[MidiControlPoint]] = {}
    for key, points in (curves or {}).items():
        normalized = normalize_controller_key(key)
        cloned[normalized] = [
            MidiControlPoint(id=new_id("midicc") if fresh_ids else point.id, tick=point.tick, value=point.value)
            for point in sorted(points, key=lambda item: (item.tick, item.id))
        ]
    return cloned


def slice_controller_curves(curves: dict[str, list[MidiControlPoint]], start_tick: int, end_tick: int) -> dict[str, list[MidiControlPoint]]:
    """Copy a clip-local half-open controller range into zero-based local ticks.

    Boundary values are interpolated so a split/copied piece preserves the continuous
    line shape instead of jumping back to the default at the cut.
    """
    start = max(0, int(start_tick))
    end = max(start, int(end_tick))
    sliced: dict[str, list[MidiControlPoint]] = {}
    if end <= start:
        return sliced
    for raw_key, raw_points in (curves or {}).items():
        key = normalize_controller_key(raw_key)
        ordered = sorted(raw_points, key=lambda item: (item.tick, item.id))
        if not ordered:
            continue
        by_tick: dict[int, int] = {}
        boundary_values = {start: control_value_at(ordered, start, key), end: control_value_at(ordered, end, key)}
        for tick, value in boundary_values.items():
            by_tick[tick - start] = int(round(value))
        for point in ordered:
            if start <= point.tick <= end:
                by_tick[point.tick - start] = point.value
        points = [MidiControlPoint(tick=tick, value=value) for tick, value in sorted(by_tick.items()) if 0 <= tick <= end - start]
        if points:
            sliced[key] = points
    return sliced


def strip_ai_instrument_expression_data(clip: MidiClip) -> None:
    """Remove AI-only performance data when a clip becomes General MIDI."""
    for note in clip.notes:
        note.articulation = "smart"
    clip.controller_curves.pop("vibrato", None)
    clip.controller_curves.pop("brightness", None)
    clip.controller_curves.pop("volume", None)
    clip.controller_curves.pop("attack", None)


def require_unique_payload_ids(items: Iterable[MidiNote | MidiControlPoint], label: str) -> None:
    seen: set[str] = set()
    for item in items:
        if item.id in seen:
            raise ValueError(f"duplicate {label} id: {item.id}")
        seen.add(item.id)


def coerce_controller_points(raw_points: Iterable[dict[str, Any] | MidiControlPoint]) -> list[MidiControlPoint]:
    points: list[MidiControlPoint] = []
    for raw in raw_points:
        if isinstance(raw, MidiControlPoint):
            point = raw
        else:
            validate_payload_object_fields(raw, MidiControlPoint, "MIDI controller point")
            point = MidiControlPoint(**dict(raw))
        points.append(point)
    require_unique_payload_ids(points, "MIDI controller point")
    return sorted(points, key=lambda item: (item.tick, item.id))


def require_midi_track(project: Project, track_id: str) -> Track:
    track = project.track(track_id)
    if track.type not in {TrackType.MIDI, TrackType.AI_INSTRUMENT}:
        raise ValueError("MIDI clip operation requires a MIDI or AI instrument track")
    return track


def find_midi_clip(project: Project, clip_id: str) -> tuple[Track, MidiClip]:
    for track in project.tracks:
        for clip in track.midi_clips:
            if clip.id == clip_id:
                return track, clip
    raise KeyError(f"MIDI clip not found: {clip_id}")


def create_midi_track(project: Project, name: str = "MIDI Track") -> Track:
    name = str(name).strip() or "MIDI Track"
    track = project.add_track(Track(name=name, type=TrackType.MIDI, color="#5aa7ff", voice_id="", language=""))
    return track


def create_midi_clip(project: Project, track_id: str, start_ticks: int, duration_ticks: int | None = None, name: str = "MIDI Clip") -> MidiClip:
    track = require_midi_track(project, track_id)
    start_ticks = int(start_ticks)
    if start_ticks < 0:
        raise ValueError("MIDI clip start must be non-negative")
    duration = int(duration_ticks or project.bar_ticks_at(start_ticks))
    if duration <= 0:
        raise ValueError("MIDI clip duration must be positive")
    clip = MidiClip(name=str(name).strip() or "MIDI Clip", start_ticks=start_ticks, duration_ticks=duration)
    track.midi_clips.append(clip)
    track.midi_clips.sort(key=lambda item: (item.start_ticks, item.id))
    project.touch()
    return clip


def _coerce_notes(raw_notes: Iterable[dict[str, Any] | MidiNote]) -> list[MidiNote]:
    notes: list[MidiNote] = []
    for raw in raw_notes:
        if isinstance(raw, MidiNote):
            note = raw
        else:
            validate_payload_object_fields(raw, MidiNote, "MIDI note")
            note = MidiNote(**dict(raw))
        notes.append(note)
    require_unique_payload_ids(notes, "MIDI note")
    return sorted(notes, key=lambda item: (item.start_ticks, item.pitch, item.id))


def replace_midi_clip_notes(project: Project, clip_id: str, raw_notes: Iterable[dict[str, Any] | MidiNote]) -> MidiClip:
    _track, clip = find_midi_clip(project, clip_id)
    original = list(clip.notes)
    try:
        clip.notes = _coerce_notes(raw_notes)
    except Exception:
        clip.notes = original
        raise
    project.touch()
    return clip


def replace_midi_clip_controller_curve(project: Project, clip_id: str, key: str, raw_points: Iterable[dict[str, Any] | MidiControlPoint]) -> MidiClip:
    _track, clip = find_midi_clip(project, clip_id)
    normalized = normalize_controller_key(key)
    original = clone_controller_curves(clip.controller_curves, fresh_ids=False)
    try:
        clip.controller_curves[normalized] = coerce_controller_points(raw_points)
        if not clip.controller_curves[normalized]:
            clip.controller_curves.pop(normalized, None)
        MidiClip.model_validate(clip.model_dump())
    except Exception:
        clip.controller_curves = original
        raise
    project.touch()
    return clip


def update_midi_clip(project: Project, clip_id: str, patch: dict[str, Any]) -> MidiClip:
    allowed = {"name", "start_ticks", "duration_ticks", "disabled", "color", "fade_in_ticks", "fade_out_ticks"}
    unknown = sorted(set(patch) - allowed)
    if unknown:
        raise ValueError("unsupported MIDI clip patch fields: " + ", ".join(unknown))
    track, clip = find_midi_clip(project, clip_id)
    original = clip.model_copy(deep=True)
    try:
        for key, value in patch.items():
            if key == "name":
                value = str(value).strip()
                if not value:
                    raise ValueError("MIDI clip name must not be empty")
            elif key in {"start_ticks", "duration_ticks"}:
                value = int(value)
                if key == "start_ticks" and value < 0:
                    raise ValueError("MIDI clip start must be non-negative")
                if key == "duration_ticks" and value <= 0:
                    raise ValueError("MIDI clip duration must be positive")
            elif key == "disabled":
                value = bool(value)
            elif key == "color":
                from bdf_studio.core.editing import normalize_clip_color
                value = normalize_clip_color(value)
            elif key in {"fade_in_ticks", "fade_out_ticks"}:
                value = int(value)
                if value < 0:
                    raise ValueError(f"{key} must be non-negative")
            setattr(clip, key, value)
        validate_midi_clip_fades(clip)
        # Force model validation of the mutated aggregate before committing.
        MidiClip.model_validate(clip.model_dump())
    except Exception:
        clip.name = original.name
        clip.start_ticks = original.start_ticks
        clip.duration_ticks = original.duration_ticks
        clip.notes = original.notes
        clip.controller_curves = original.controller_curves
        clip.disabled = original.disabled
        clip.color = original.color
        clip.fade_in_ticks = original.fade_in_ticks
        clip.fade_out_ticks = original.fade_out_ticks
        raise
    track.midi_clips.sort(key=lambda item: (item.start_ticks, item.id))
    project.touch()
    return clip


def delete_midi_clip(project: Project, clip_id: str) -> bool:
    track, clip = find_midi_clip(project, clip_id)
    before = len(track.midi_clips)
    track.midi_clips = [item for item in track.midi_clips if item.id != clip_id]
    deleted = len(track.midi_clips) != before
    if deleted:
        project.touch()
    return deleted


def validate_midi_clip_fades(clip: MidiClip) -> None:
    if clip.fade_in_ticks + clip.fade_out_ticks > clip.duration_ticks:
        raise ValueError("MIDI clip fade-in plus fade-out must not exceed clip duration")


@dataclass(frozen=True)
class MidiCrossfadeInterval:
    start_ticks: int
    end_ticks: int
    role: Literal["outgoing", "incoming"]
    other_clip_id: str


def midi_crossfade_intervals(track: Track, clip: MidiClip) -> list[MidiCrossfadeInterval]:
    """Automatic overlap intervals for same-track MIDI clips.

    ACE documents cross-fades when dragging a fade across connected clips but does
    not document MIDI-specific shaping. BDF Studio uses the same equal-power overlap
    approximation as audio clips and keeps that boundary explicit.
    """
    if clip.disabled or clip.duration_ticks <= 0:
        return []
    ordered = sorted((item for item in track.midi_clips if not item.disabled), key=lambda item: (item.start_ticks, item.id))
    positions = {item.id: index for index, item in enumerate(ordered)}
    clip_start = clip.start_ticks
    clip_end = clip.end_ticks
    intervals: list[MidiCrossfadeInterval] = []
    for other in ordered:
        if other.id == clip.id:
            continue
        start = max(clip_start, other.start_ticks)
        end = min(clip_end, other.end_ticks)
        if end <= start:
            continue
        role: Literal["outgoing", "incoming"] = "outgoing" if positions[clip.id] < positions[other.id] else "incoming"
        intervals.append(MidiCrossfadeInterval(start, end, role, other.id))
    return intervals


def midi_crossfade_gain_at(track: Track, clip: MidiClip, position_ticks: float) -> float:
    gain = 1.0
    for interval in midi_crossfade_intervals(track, clip):
        if position_ticks < interval.start_ticks or position_ticks > interval.end_ticks:
            continue
        progress = max(0.0, min(1.0, (position_ticks - interval.start_ticks) / max(1e-9, interval.end_ticks - interval.start_ticks)))
        gain *= math.cos(progress * math.pi / 2.0) if interval.role == "outgoing" else math.sin(progress * math.pi / 2.0)
    return gain


def duplicate_midi_clip(project: Project, clip_id: str) -> MidiClip:
    """Duplicate a MIDI clip immediately after its visible end with fresh ids."""
    track, clip = find_midi_clip(project, clip_id)
    duplicate = clip.model_copy(deep=True)
    duplicate.id = new_id("midiclip")
    duplicate.start_ticks = clip.end_ticks
    duplicate.notes = [
        note.model_copy(update={"id": new_id("midinote")})
        for note in duplicate.notes
    ]
    duplicate.controller_curves = clone_controller_curves(duplicate.controller_curves)
    track.midi_clips.append(duplicate)
    track.midi_clips.sort(key=lambda item: (item.start_ticks, item.id))
    project.touch()
    return duplicate


def clone_midi_clip_for_insert(clip: MidiClip, start_ticks: int) -> MidiClip:
    start_ticks = int(start_ticks)
    if start_ticks < 0:
        raise ValueError("MIDI clip paste start must be non-negative")
    duplicate = clip.model_copy(deep=True)
    duplicate.id = new_id("midiclip")
    duplicate.start_ticks = start_ticks
    duplicate.notes = [
        note.model_copy(update={"id": new_id("midinote")})
        for note in duplicate.notes
    ]
    duplicate.controller_curves = clone_controller_curves(duplicate.controller_curves)
    validate_midi_clip_fades(duplicate)
    MidiClip.model_validate(duplicate.model_dump())
    return duplicate


def paste_midi_clip(project: Project, clip_id: str, target_track_id: str, start_ticks: int) -> tuple[MidiClip, bool]:
    """Paste a MIDI clip onto a MIDI/AI-instrument track with fresh ids.

    Returns `(clip, type_conversion)`. BDF Studio's clip model currently carries no
    proprietary lyric payload. Instrument articulations/expression controls are stripped when converting
    to General MIDI, matching ACE's documented type-specific payload loss; vocal-clip
    conversion remains absent.
    """
    source_track, source = find_midi_clip(project, clip_id)
    target = require_midi_track(project, target_track_id)
    duplicate = clone_midi_clip_for_insert(source, start_ticks)
    type_conversion = source_track.type != target.type
    if type_conversion and target.type == TrackType.MIDI:
        strip_ai_instrument_expression_data(duplicate)
    target.midi_clips.append(duplicate)
    target.midi_clips.sort(key=lambda item: (item.start_ticks, item.id))
    project.touch()
    return duplicate, type_conversion


def move_midi_clip(project: Project, clip_id: str, target_track_id: str, start_ticks: int) -> tuple[MidiClip, bool]:
    """Move a MIDI clip to a MIDI/AI-instrument track and tick position.

    This is the documented ACE type-conversion path: moving a MIDI clip onto a
    different MIDI-capable track type changes how the track interprets it. BDF Studio
    strips instrument articulations/expression controls when converting to a General MIDI track because
    ACE documents type-specific payload loss; vocal-clip conversion remains absent.
    """
    start_ticks = int(start_ticks)
    if start_ticks < 0:
        raise ValueError("MIDI clip move start must be non-negative")
    source_track, clip = find_midi_clip(project, clip_id)
    target = require_midi_track(project, target_track_id)
    type_conversion = source_track.type != target.type
    if type_conversion and target.type == TrackType.MIDI:
        strip_ai_instrument_expression_data(clip)
    if source_track.id != target.id:
        source_track.midi_clips = [item for item in source_track.midi_clips if item.id != clip.id]
        target.midi_clips.append(clip)
    clip.start_ticks = start_ticks
    target.midi_clips.sort(key=lambda item: (item.start_ticks, item.id))
    source_track.midi_clips.sort(key=lambda item: (item.start_ticks, item.id))
    project.touch()
    return clip, type_conversion


def place_imported_midi_project(project: Project, imported: Project, target_track_id: str | None = None, start_ticks: int = 0) -> dict[str, Any]:
    """Place clips parsed from a General MIDI file into an existing project.

    Tick positions/durations are scaled by PPQ. Imported tempo maps are deliberately
    not merged into the destination project; playback follows the destination tempo.
    Without a target track, one new General MIDI track is created per source MIDI
    track. With a target, all source clips are merged onto that MIDI-capable track.
    These are explicit bounded BDF Studio interpretations because ACE documents clip
    import but not exact multi-track placement semantics.
    """
    start_ticks = int(start_ticks)
    if start_ticks < 0:
        raise ValueError("MIDI import placement start must be non-negative")
    source_rows = [(track, clip) for track in imported.tracks for clip in track.midi_clips]
    if not source_rows:
        raise ValueError("MIDI file contains no General MIDI clips")
    scale = project.ppq / max(1, imported.ppq)

    def scaled_clip(source: MidiClip) -> MidiClip:
        duration = max(1, int(round(source.duration_ticks * scale)))
        clip = MidiClip(
            name=source.name,
            start_ticks=start_ticks + max(0, int(round(source.start_ticks * scale))),
            duration_ticks=duration,
            disabled=source.disabled,
            fade_in_ticks=min(duration, max(0, int(round(source.fade_in_ticks * scale)))),
            fade_out_ticks=0,
            notes=[],
            controller_curves={},
        )
        clip.fade_out_ticks = min(max(0, duration - clip.fade_in_ticks), max(0, int(round(source.fade_out_ticks * scale))))
        clip.notes = [
            MidiNote(
                start_ticks=max(0, int(round(note.start_ticks * scale))),
                duration_ticks=max(1, int(round(note.duration_ticks * scale))),
                pitch=note.pitch,
                velocity=note.velocity,
            )
            for note in source.notes
        ]
        clip.controller_curves = {}
        for key, points in (source.controller_curves or {}).items():
            normalized = normalize_controller_key(key)
            clip.controller_curves[normalized] = [
                MidiControlPoint(tick=max(0, int(round(point.tick * scale))), value=point.value)
                for point in points
            ]
        validate_midi_clip_fades(clip)
        MidiClip.model_validate(clip.model_dump())
        return clip

    placed_clips: list[MidiClip] = []
    touched_tracks: list[Track] = []
    target_rows: list[tuple[Track, list[MidiClip]]] = []
    if target_track_id:
        target_rows.append((require_midi_track(project, target_track_id), [clip for _track, clip in source_rows]))
    else:
        for source_track in imported.tracks:
            if not source_track.midi_clips:
                continue
            target = create_midi_track(project, source_track.name or "Imported MIDI")
            target.midi_channel = source_track.midi_channel
            target.midi_program = source_track.midi_program
            target_rows.append((target, list(source_track.midi_clips)))
    for target, clips_source in target_rows:
        for source in clips_source:
            clip = scaled_clip(source)
            target.midi_clips.append(clip)
            placed_clips.append(clip)
        target.midi_clips.sort(key=lambda item: (item.start_ticks, item.id))
        touched_tracks.append(target)
    project.touch()
    return {
        "clips": placed_clips,
        "tracks": touched_tracks,
        "ppq_scaled": abs(scale - 1.0) > 1e-9,
        "tempo_map_imported": False,
    }


def split_midi_clip(project: Project, clip_id: str, split_ticks: int) -> tuple[MidiClip, MidiClip]:
    """Split a MIDI clip at an absolute project tick.

    Notes crossing the boundary are cut into left/right portions so no audio leaks
    outside either visible clip; this explicit bounded behavior preserves playback.
    """
    track, clip = find_midi_clip(project, clip_id)
    if isinstance(split_ticks, bool) or (isinstance(split_ticks, float) and not split_ticks.is_integer()):
        raise ValueError("split_ticks must be an integer")
    split_ticks = int(split_ticks)
    end = clip.end_ticks
    if split_ticks <= clip.start_ticks or split_ticks >= end:
        raise ValueError("MIDI clip split point must be inside the clip")
    left_duration = split_ticks - clip.start_ticks
    right_duration = end - split_ticks
    left_notes: list[MidiNote] = []
    right_notes: list[MidiNote] = []
    for note in clip.notes:
        note_start = max(0, int(note.start_ticks))
        note_end = int(note.end_ticks)
        if note_end <= note_start:
            continue
        if note_start < left_duration:
            left_notes.append(note.model_copy(update={
                "id": new_id("midinote"),
                "start_ticks": note_start,
                "duration_ticks": min(note_end, left_duration) - note_start,
            }))
        if note_end > left_duration:
            right_start = max(0, note_start - left_duration)
            right_end = note_end - left_duration
            right_notes.append(note.model_copy(update={
                "id": new_id("midinote"),
                "start_ticks": right_start,
                "duration_ticks": right_end - right_start,
            }))
    original_clip = clip.model_copy(deep=True)
    right = clip.model_copy(deep=True)
    right.id = new_id("midiclip")
    right.start_ticks = split_ticks
    right.duration_ticks = right_duration
    right.notes = right_notes
    # Explicit interpretation because ACE does not document fade ownership after a
    # MIDI split: outer edge fades stay on their respective outer clips; the new
    # internal split boundary itself gets no artificial fade.
    right.fade_in_ticks = 0
    right.fade_out_ticks = min(clip.fade_out_ticks, right_duration)
    left_curves = slice_controller_curves(clip.controller_curves, 0, left_duration)
    max_curve_tick = max(
        [clip.duration_ticks]
        + [int(point.tick) for points in (clip.controller_curves or {}).values() for point in points]
    )
    right_curves = slice_controller_curves(clip.controller_curves, left_duration, max_curve_tick)
    if max_curve_tick > clip.duration_ticks:
        # Ensure the visible right trim edge also carries an explicit anchor for playback/export.
        for key, raw_points in (clip.controller_curves or {}).items():
            normalized_key = normalize_controller_key(key)
            if normalized_key in right_curves and raw_points:
                edge_val = int(round(control_value_at(raw_points, clip.duration_ticks, normalized_key)))
                merged = [pt for pt in right_curves[normalized_key] if pt.tick != right_duration]
                merged.append(MidiControlPoint(tick=right_duration, value=edge_val))
                right_curves[normalized_key] = sorted(merged, key=lambda item: (item.tick, item.id))
    right.controller_curves = right_curves
    try:
        clip.duration_ticks = left_duration
        clip.notes = left_notes
        clip.controller_curves = left_curves
        clip.fade_in_ticks = min(clip.fade_in_ticks, left_duration)
        clip.fade_out_ticks = 0
        validate_midi_clip_fades(clip)
        validate_midi_clip_fades(right)
        MidiClip.model_validate(clip.model_dump())
        MidiClip.model_validate(right.model_dump())
    except Exception:
        clip.name = original_clip.name
        clip.start_ticks = original_clip.start_ticks
        clip.duration_ticks = original_clip.duration_ticks
        clip.notes = original_clip.notes
        clip.controller_curves = original_clip.controller_curves
        clip.disabled = original_clip.disabled
        clip.fade_in_ticks = original_clip.fade_in_ticks
        clip.fade_out_ticks = original_clip.fade_out_ticks
        raise
    index = track.midi_clips.index(clip)
    track.midi_clips.insert(index + 1, right)
    track.midi_clips.sort(key=lambda item: (item.start_ticks, item.id))
    project.touch()
    return clip, right


def visible_midi_notes(clip: MidiClip) -> list[MidiNote]:
    """Visible clip-local notes, cut at the right clip boundary.

    ACE does not document whether a note starting inside a trimmed MIDI clip sustains
    beyond the clip edge. BDF Studio explicitly cuts it at the boundary instead of silently
    leaking audio outside the visible clip.
    """
    visible: list[MidiNote] = []
    for note in clip.notes:
        start = max(0, note.start_ticks)
        end = min(int(clip.duration_ticks), note.end_ticks)
        if end > start:
            visible.append(note.model_copy(update={"start_ticks": start, "duration_ticks": end - start}))
    return visible
