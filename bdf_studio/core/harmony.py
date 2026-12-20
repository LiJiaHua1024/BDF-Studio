"""Deterministic editable vocal harmony generation.

This is an BDF Studio writing aid, not a reproduction of undocumented proprietary ACE
smart-harmony logic. It uses chord-scale context when a chord track event is active
and an explicit scale fallback otherwise, then writes ordinary editable vocal notes.
"""
from __future__ import annotations

import math
from typing import Any, Literal

from bdf_studio.core.chords import validate_chord_track
from bdf_studio.core.editing import validate_project
from bdf_studio.core.models import (
    ChordEvent,
    Project,
    Track,
    TrackType,
    VocalAutomation,
    VocalClip,
    ensure_track_vocal_clip_integrity,
    new_id,
)

SCALE_INTERVALS: dict[str, list[int]] = {
    "major": [0, 2, 4, 5, 7, 9, 11],
    "minor": [0, 2, 3, 5, 7, 8, 10],
    "harmonic_minor": [0, 2, 3, 5, 7, 8, 11],
    "melodic_minor": [0, 2, 3, 5, 7, 9, 11],
    "major_pentatonic": [0, 2, 4, 7, 9],
    "minor_pentatonic": [0, 3, 5, 7, 10],
    "blues": [0, 3, 5, 6, 7, 10],
    "dorian": [0, 2, 3, 5, 7, 9, 10],
    "phrygian": [0, 1, 3, 5, 7, 8, 10],
    "lydian": [0, 2, 4, 6, 7, 9, 11],
    "lydian_augmented": [0, 2, 4, 6, 8, 9, 11],
    "mixolydian": [0, 2, 4, 5, 7, 9, 10],
    "locrian": [0, 1, 3, 5, 6, 8, 10],
}

HARMONY_MODES: dict[str, dict[str, Any]] = {
    "third_up": {"degree_steps": 2, "direction": 1, "chromatic": 4, "suffix": "+3rd"},
    "third_down": {"degree_steps": 2, "direction": -1, "chromatic": 4, "suffix": "-3rd"},
    "fifth_up": {"degree_steps": 4, "direction": 1, "chromatic": 7, "suffix": "+5th"},
    "fifth_down": {"degree_steps": 4, "direction": -1, "chromatic": 7, "suffix": "-5th"},
    "octave_up": {"degree_steps": 0, "direction": 1, "chromatic": 12, "suffix": "+8ve"},
    "octave_down": {"degree_steps": 0, "direction": -1, "chromatic": 12, "suffix": "-8ve"},
}

MAX_HARMONY_DELAY_TICKS = 240
MIN_PITCH = 0
MAX_PITCH = 127


AUTOMATION_LANES = ("pitch_cents", "dynamic", "air", "falsetto", "tension", "energy", "gender", "volume", "pan")


def shifted_automation(automation: VocalAutomation, delay_ticks: int) -> VocalAutomation:
    """Copy vocal automation lanes with arrangement ticks shifted for the harmony voice.

    Relative pitch automation is transposition-invariant and is preserved. A lane
    containing explicit absolute-pitch references is omitted instead of forcing the
    harmony voice back onto the source melody with an incorrectly untransposed lane.
    """
    copied = automation.model_copy(deep=True)
    if any(point.absolute_pitch is not None for point in copied.pitch_cents):
        copied.pitch_cents = []
    shift = int(delay_ticks)
    if shift:
        for lane in AUTOMATION_LANES:
            for point in getattr(copied, lane):
                point.ticks = int(point.ticks) + shift
    return copied


def valid_scale_type(scale_type: str) -> str:
    value = str(scale_type or "major")
    if value not in SCALE_INTERVALS:
        choices = ", ".join(SCALE_INTERVALS)
        raise ValueError(f"unsupported harmony scale type: {scale_type}; choose one of: {choices}")
    return value


def _scale_pitch_classes(root: int, scale_type: str) -> list[int]:
    if not 0 <= int(root) <= 11:
        raise ValueError("harmony scale root must be a pitch class 0–11")
    intervals = SCALE_INTERVALS[valid_scale_type(scale_type)]
    return sorted({(int(root) + interval) % 12 for interval in intervals})


def _scale_for_chord(chord: ChordEvent) -> tuple[int, str]:
    """Map common chord qualities to explicit chord-scale collections.

    This is a documented approximation used only to choose diatonic harmony quality;
    it is not a claim about ACE's proprietary harmony engine.
    """
    quality = chord.quality
    if quality.startswith("minor"):
        return int(chord.root), "minor"
    if "diminished" in quality:
        return int(chord.root), "locrian"
    if quality.startswith("dominant") or quality.startswith("sus"):
        return int(chord.root), "mixolydian"
    if quality == "augmented":
        return int(chord.root), "lydian_augmented"
    return int(chord.root), "major"


def chord_event_at_tick(project: Project, ticks: int) -> ChordEvent | None:
    """Return the exact active chord event at an arrangement tick, honoring clip loops."""
    position = int(ticks)
    for clip in sorted(project.chord_track.clips, key=lambda item: (item.start_ticks, item.id)):
        cycle = max(1, int(clip.duration_ticks))
        end = int(clip.start_ticks) + cycle * (int(clip.loop_count) + 1)
        if not int(clip.start_ticks) <= position < end:
            continue
        local = (position - int(clip.start_ticks)) % cycle
        for chord in sorted(clip.chords, key=lambda item: (item.start_ticks, item.id)):
            if int(chord.start_ticks) <= local < int(chord.start_ticks) + int(chord.duration_ticks):
                return chord
        return None
    return None


def _shift_harmony_pitch_detail(
    pitch: int,
    mode: str,
    chord: ChordEvent | None = None,
    scale_root: int = 0,
    scale_type: str = "major",
) -> tuple[int, int]:
    spec = HARMONY_MODES.get(str(mode or ""))
    if spec is None:
        choices = ", ".join(HARMONY_MODES)
        raise ValueError(f"unsupported harmony mode: {mode}; choose one of: {choices}")
    source = int(pitch)
    if not MIN_PITCH <= source <= MAX_PITCH:
        raise ValueError("source harmony pitch must be a valid MIDI pitch 0–127")
    if mode.startswith("octave"):
        return source, source + int(spec["direction"]) * int(spec["chromatic"])

    if chord is not None:
        root, active_scale = _scale_for_chord(chord)
    else:
        root, active_scale = int(scale_root), valid_scale_type(scale_type)
    intervals = SCALE_INTERVALS[active_scale]
    direction = int(spec["direction"])
    chromatic_delta = direction * int(spec["chromatic"])

    classes = sorted({(root + interval) % 12 for interval in intervals})
    if len(classes) == 7:
        pc = source % 12
        if pc in classes:
            degree = classes.index(pc)
            target_degree = degree + direction * int(spec["degree_steps"])
            octave_delta, target_index = divmod(target_degree, len(classes))
            delta = (classes[target_index] - pc) + 12 * octave_delta
            shifted = source + delta
        else:
            shifted = source + chromatic_delta
    elif classes:
        target_pitch = source + chromatic_delta
        candidates = [
            cand
            for cand in range(target_pitch - 6, target_pitch + 7)
            if (cand % 12) in classes and ((cand - source) * direction > 0)
        ]
        if candidates:
            shifted = min(candidates, key=lambda c: (abs(c - target_pitch), -direction * c))
        else:
            shifted = target_pitch
    else:
        shifted = source + chromatic_delta
    return source, shifted


def shift_harmony_pitch(
    pitch: int,
    mode: str,
    chord: ChordEvent | None = None,
    scale_root: int = 0,
    scale_type: str = "major",
    *,
    out_of_range: Literal["fold", "clamp", "raise"] = "fold",
) -> int:
    """Shift one MIDI pitch using chord-scale context or an explicit scale fallback.

    Scale membership preserves diatonic third/fifth quality. Melody notes outside the
    active seven-note collection use bounded chromatic intervals rather than guessing
    an enharmonic degree. Octaves are exact in every mode. Out-of-range shifts default
    to octave folding so pitch class and harmonic interval remain intact.
    """
    _source, shifted = _shift_harmony_pitch_detail(pitch, mode, chord, scale_root, scale_type)
    if MIN_PITCH <= shifted <= MAX_PITCH:
        return shifted
    if out_of_range == "raise":
        raise ValueError(f"shifted harmony pitch {shifted} is outside valid MIDI range {MIN_PITCH}–{MAX_PITCH}")
    if out_of_range == "clamp":
        return max(MIN_PITCH, min(MAX_PITCH, shifted))
    if out_of_range != "fold":
        raise ValueError(f"unsupported out_of_range policy: {out_of_range}")
    folded = shifted
    while folded > MAX_PITCH:
        folded -= 12
    while folded < MIN_PITCH:
        folded += 12
    return max(MIN_PITCH, min(MAX_PITCH, folded))


def create_harmony_track(
    project: Project,
    track_id: str,
    mode: str,
    delay_ticks: int = 0,
    volume: float = 0.65,
    scale_root: int = 0,
    scale_type: str = "major",
    name: str | None = None,
) -> Track:
    """Create one non-destructive editable harmony vocal track after the source."""
    spec = HARMONY_MODES.get(str(mode or ""))
    if spec is None:
        choices = ", ".join(HARMONY_MODES)
        raise ValueError(f"unsupported harmony mode: {mode}; choose one of: {choices}")
    source = project.track(track_id)
    if source.type != TrackType.VOCAL:
        raise ValueError("harmony generation requires a vocal track")
    if not source.notes:
        raise ValueError("harmony generation requires a track with notes")
    delay = int(round(delay_ticks))
    if not 0 <= delay <= MAX_HARMONY_DELAY_TICKS:
        raise ValueError(f"harmony delay must be within 0–{MAX_HARMONY_DELAY_TICKS} ticks")
    level = float(volume)
    if not math.isfinite(level) or not 0.0 <= level <= 1.0:
        raise ValueError("harmony volume must be normalized in [0, 1]")
    if not 0 <= int(scale_root) <= 11:
        raise ValueError("harmony scale root must be a pitch class 0–11")
    valid_scale_type(scale_type)
    validate_chord_track(project)

    harmony = Track(
        name=(name or f"{source.name} {spec['suffix']}").strip(),
        type=TrackType.VOCAL,
        color=source.color,
        voice_id=source.voice_id,
        reference_voice_path=source.reference_voice_path,
        unison_enabled=source.unison_enabled,
        unison_offset_ms=source.unison_offset_ms,
        unison_spread=source.unison_spread,
        unison_voices=[voice.model_copy(deep=True) for voice in source.unison_voices],
        openutau_singer=source.openutau_singer,
        openutau_phonemizer=source.openutau_phonemizer,
        language=source.language,
        volume=level,
        pan=source.pan,
        midi_channel=source.midi_channel,
        midi_program=source.midi_program,
        room_x=source.room_x,
        room_distance=source.room_distance,
        vocal_render_mode=source.vocal_render_mode,
        vocal_control_mode=source.vocal_control_mode,
        vocal_pitch_shift=source.vocal_pitch_shift,
        vocal_auto_shift=source.vocal_auto_shift,
        vocal_engine=source.vocal_engine,
        diffsinger_voicebank_id=source.diffsinger_voicebank_id,
        diffsinger_vocoder_id=source.diffsinger_vocoder_id,
        diffsinger_speaker_mix=dict(source.diffsinger_speaker_mix or {}),
        diffsinger_steps=source.diffsinger_steps,
        diffsinger_depth=source.diffsinger_depth,
        diffsinger_language=source.diffsinger_language,
    )
    for voice in harmony.unison_voices:
        voice.id = new_id("unisonvoice")
    harmony.effects = [effect.model_copy(deep=True) for effect in source.effects]
    for effect in harmony.effects:
        effect.id = new_id("fx")
    harmony.automation = shifted_automation(source.automation, delay)

    clip_id_map: dict[str, str] = {}
    for clip in source.vocal_clips or []:
        copied = VocalClip(
            name=clip.name,
            start_ticks=int(clip.start_ticks) + delay,
            duration_ticks=max(1, int(clip.duration_ticks)),
            disabled=bool(clip.disabled),
            color=clip.color,
            automation=shifted_automation(clip.automation, delay),
        )
        clip_id_map[clip.id] = copied.id
        harmony.vocal_clips.append(copied)

    folded_notes: list[dict[str, Any]] = []
    for original in source.sorted_notes():
        note = original.model_copy(deep=True)
        note.id = new_id("note")
        note.start_ticks = max(0, int(original.start_ticks) + delay)
        midpoint = int(original.start_ticks) + max(1, int(original.duration_ticks)) // 2
        chord = chord_event_at_tick(project, midpoint)
        _src, raw_shifted = _shift_harmony_pitch_detail(int(original.pitch), mode, chord, int(scale_root), scale_type)
        note.pitch = shift_harmony_pitch(int(original.pitch), mode, chord, int(scale_root), scale_type, out_of_range="fold")
        if raw_shifted != note.pitch:
            folded_notes.append({
                "note_id": note.id,
                "source_pitch": int(original.pitch),
                "unfolded_pitch": int(raw_shifted),
                "folded_pitch": int(note.pitch),
            })
        note.clip_id = clip_id_map.get(original.clip_id or "")
        harmony.notes.append(note)

    harmony.breaths = []
    for breath in source.breaths:
        copied_breath = breath.model_copy(deep=True)
        copied_breath.id = new_id("br")
        copied_breath.start_ticks = max(0, int(breath.start_ticks) + delay)
        harmony.breaths.append(copied_breath)
    harmony.notes.sort(key=lambda item: (item.start_ticks, item.pitch, item.id))
    ensure_track_vocal_clip_integrity(harmony, project.ppq)

    index = project.tracks.index(source)
    project.tracks.insert(index + 1, harmony)
    had_warnings = "harmony_warnings" in project.metadata
    if folded_notes:
        warnings_map = project.metadata.setdefault("harmony_warnings", {})
        if isinstance(warnings_map, dict):
            warnings_map[harmony.id] = {
                "source_track_id": source.id,
                "mode": mode,
                "policy": "octave_fold",
                "folded_note_count": len(folded_notes),
                "details": folded_notes[:20],
            }
    try:
        validate_project(project)
    except Exception:
        project.tracks.remove(harmony)
        if not had_warnings:
            project.metadata.pop("harmony_warnings", None)
        elif isinstance(project.metadata.get("harmony_warnings"), dict):
            project.metadata["harmony_warnings"].pop(harmony.id, None)
        raise
    project.touch()
    return harmony


def harmony_modes() -> list[dict[str, str]]:
    return [{"id": key, "suffix": str(value["suffix"])} for key, value in HARMONY_MODES.items()]


def harmony_catalog() -> dict[str, object]:
    """Return the complete public generation vocabulary agents need before mutating a project."""
    return {
        "modes": harmony_modes(),
        "supported": sorted(HARMONY_MODES),
        "scale_types": list(SCALE_INTERVALS),
    }
