"""Chord-track model operations and deterministic piano synthesis.

ACE documents the interaction concepts but not its proprietary piano instrument,
default chord names, or complete quality list. The synthesis below is an explicit
additive/modeled BDF Studio piano approximation, not copied ACE DSP or fake silence.
"""
from __future__ import annotations

import math
from collections.abc import Iterable

import numpy as np

from bdf_studio.core.models import ChordClip, ChordEvent, Project, new_id

CHORD_QUALITIES = {
    "major": [0, 4, 7],
    "minor": [0, 3, 7],
    "dominant7": [0, 4, 7, 10],
    "major7": [0, 4, 7, 11],
    "minor7": [0, 3, 7, 10],
    "diminished": [0, 3, 6],
    "augmented": [0, 4, 8],
    "sus2": [0, 2, 7],
    "sus4": [0, 5, 7],
    # Common-harmony BDF Studio extension. ACE documentation examples do not publish
    # a complete proprietary quality catalog, so these additions are truthful local
    # vocabulary rather than claimed exact ACE parity.
    "major6": [0, 4, 7, 9],
    "minor6": [0, 3, 7, 9],
    "half_diminished7": [0, 3, 6, 10],
    "diminished7": [0, 3, 6, 9],
    "dominant7sus4": [0, 5, 7, 10],
    "add9": [0, 4, 7, 14],
    "minor_add9": [0, 3, 7, 14],
    "dominant9": [0, 4, 7, 10, 14],
    "major9": [0, 4, 7, 11, 14],
    "minor9": [0, 3, 7, 10, 14],
}
DEFAULT_PROGRESSION = [(0, "major"), (9, "minor"), (5, "major"), (7, "major")]
ROOT_NAMES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]


def chord_pitch_classes(chord: ChordEvent) -> list[int]:
    intervals = CHORD_QUALITIES.get(chord.quality)
    if intervals is None:
        raise ValueError(f"unsupported chord quality: {chord.quality}")
    return sorted({(int(chord.root) + interval) % 12 for interval in intervals})


def chord_label(chord: ChordEvent) -> str:
    suffix = {
        "major": "", "minor": "m", "dominant7": "7", "major7": "maj7", "minor7": "m7",
        "diminished": "dim", "augmented": "aug", "sus2": "sus2", "sus4": "sus4",
        "major6": "6", "minor6": "m6", "half_diminished7": "m7♭5", "diminished7": "dim7",
        "dominant7sus4": "7sus4", "add9": "add9", "minor_add9": "madd9",
        "dominant9": "9", "major9": "maj9", "minor9": "m9",
    }.get(chord.quality, chord.quality)
    label = f"{ROOT_NAMES[chord.root]}{suffix}"
    if chord.bass_pc is not None and chord.bass_pc != chord.root:
        label += f"/{ROOT_NAMES[chord.bass_pc]}"
    return label


def chord_voicing(chord: ChordEvent) -> list[int]:
    """Return deterministic pianistic MIDI voicings for a chord event.

    The bass occupies MIDI 36–47 when an inversion is explicit. Upper voices are
    compact chord tones above the bass, centered around the C3–C5 piano register.
    """
    pcs = chord_pitch_classes(chord)
    if chord.bass_pc is None or chord.bass_pc == chord.root:
        root_midi = 48 + int(chord.root)
        intervals = CHORD_QUALITIES[chord.quality]
        notes = [root_midi + interval for interval in intervals]
        if len(notes) == 3:
            notes.append(root_midi + 12)
        return sorted(set(notes))
    bass_pc = int(chord.bass_pc)
    bass = 36 + bass_pc
    upper: list[int] = []
    for octave in range(4, 7):
        for pc in pcs:
            midi = octave * 12 + pc
            if midi > bass + 2 and midi <= bass + 24:
                upper.append(midi)
    compact: list[int] = []
    for pc in pcs:
        candidates = [midi for midi in upper if midi % 12 == pc]
        if candidates:
            compact.append(min(candidates))
    return sorted(set([bass] + compact))


def validate_chord_track(project: Project) -> None:
    clips = sorted(project.chord_track.clips, key=lambda clip: (clip.start_ticks, clip.id))
    for left, right in zip(clips, clips[1:], strict=False):
        left_end = left.start_ticks + left.duration_ticks * (left.loop_count + 1)
        if right.start_ticks < left_end:
            raise ValueError("chord clips may not overlap; move or resize the conflicting clip")
    for clip in clips:
        ordered = sorted(clip.chords, key=lambda chord: (chord.start_ticks, chord.id))
        if not ordered:
            raise ValueError("chord clips require at least one chord")
        for chord in ordered:
            chord_pitch_classes(chord)
            if chord.start_ticks + chord.duration_ticks > clip.duration_ticks:
                raise ValueError("chord events must remain inside their clip progression cycle")
        for left, right in zip(ordered, ordered[1:], strict=False):
            if right.start_ticks < left.start_ticks + left.duration_ticks:
                raise ValueError("chord events may not overlap inside a chord clip")
        clip.chords = ordered
    project.chord_track.clips = clips


def create_default_chord_clip(project: Project, start_ticks: int) -> ChordClip:
    start = max(0, int(round(start_ticks)))
    chords: list[ChordEvent] = []
    cursor = 0
    for root, quality in DEFAULT_PROGRESSION:
        measure = project.bar_ticks_at(start + cursor)
        chords.append(ChordEvent(start_ticks=cursor, duration_ticks=measure, root=root, quality=quality))
        cursor += measure
    clip = ChordClip(start_ticks=start, duration_ticks=max(1, cursor), chords=chords)
    project.chord_track.clips.append(clip)
    validate_chord_track(project)
    project.touch()
    return clip


def configure_chord_track(project: Project, visible: bool | None = None, mute: bool | None = None, volume: float | None = None):
    if visible is not None:
        project.chord_track.visible = bool(visible)
    if mute is not None:
        project.chord_track.mute = bool(mute)
    if volume is not None:
        value = float(volume)
        if not math.isfinite(value) or not 0.0 <= value <= 2.0:
            raise ValueError("chord volume must be within 0–2")
        project.chord_track.volume = value
    project.touch()
    return project.chord_track


def chord_clip(project: Project, clip_id: str) -> ChordClip:
    for clip in project.chord_track.clips:
        if clip.id == clip_id:
            return clip
    raise KeyError(f"chord clip not found: {clip_id}")


def update_chord_event(project: Project, clip_id: str, chord_id: str, root: int | None = None, quality: str | None = None, bass_pc: int | None | object = ...) -> ChordEvent:
    clip = chord_clip(project, clip_id)
    chord = next((item for item in clip.chords if item.id == chord_id), None)
    if chord is None:
        raise KeyError(f"chord not found: {chord_id}")
    if root is not None:
        if not 0 <= int(root) <= 11:
            raise ValueError("chord root must be a pitch class 0–11")
        chord.root = int(root)
    if quality is not None:
        if quality not in CHORD_QUALITIES:
            raise ValueError(f"unsupported chord quality: {quality}")
        chord.quality = quality
    if bass_pc is not ...:
        if bass_pc is not None and not 0 <= int(bass_pc) <= 11:
            raise ValueError("chord bass must be a pitch class 0–11 or null")
        chord.bass_pc = None if bass_pc is None else int(bass_pc)
    validate_chord_track(project)
    project.touch()
    return chord


def insert_chord_after(project: Project, clip_id: str, chord_id: str | None = None) -> ChordEvent:
    clip = chord_clip(project, clip_id)
    ordered = sorted(clip.chords, key=lambda chord: chord.start_ticks)
    if chord_id is None:
        anchor = ordered[-1]
        index = len(ordered) - 1
    else:
        index = next((i for i, item in enumerate(ordered) if item.id == chord_id), -1)
        if index < 0:
            raise KeyError(f"chord not found: {chord_id}")
        anchor = ordered[index]
    start = anchor.start_ticks + anchor.duration_ticks
    next_start = ordered[index + 1].start_ticks if index + 1 < len(ordered) else clip.duration_ticks
    available = next_start - start
    if available <= 0:
        # ACE documents + insertion but not collision behavior. BDF Studio uses a
        # bounded musical interpretation: split a contiguous anchor in half; for
        # a one-tick anchor, extend the progression cycle at the end.
        if anchor.duration_ticks >= 2:
            original = anchor.duration_ticks
            anchor.duration_ticks = original // 2
            start = anchor.start_ticks + anchor.duration_ticks
            duration = original - anchor.duration_ticks
        elif index + 1 == len(ordered):
            duration = max(1, project.ppq)
            clip.duration_ticks = max(clip.duration_ticks, start + duration)
        else:
            raise ValueError("no room to insert a chord")
    else:
        duration = min(anchor.duration_ticks, available)
    chord = ChordEvent(start_ticks=start, duration_ticks=duration, root=anchor.root, quality=anchor.quality, bass_pc=anchor.bass_pc)
    clip.chords.append(chord)
    validate_chord_track(project)
    project.touch()
    return chord


def resize_chord_event(project: Project, clip_id: str, chord_id: str, duration_ticks: int) -> ChordEvent:
    clip = chord_clip(project, clip_id)
    ordered = sorted(clip.chords, key=lambda chord: chord.start_ticks)
    index = next((i for i, item in enumerate(ordered) if item.id == chord_id), -1)
    if index < 0:
        raise KeyError(f"chord not found: {chord_id}")
    chord = ordered[index]
    duration = max(1, int(round(duration_ticks)))
    old_chord_duration = chord.duration_ticks
    old_clip_duration = clip.duration_ticks
    if index + 1 < len(ordered):
        next_start = ordered[index + 1].start_ticks
        chord.duration_ticks = min(duration, max(1, next_start - chord.start_ticks))
    else:
        # Extending the final chord may extend the progression cycle.
        chord.duration_ticks = duration
    clip.duration_ticks = max(clip.duration_ticks, ordered[-1].start_ticks + ordered[-1].duration_ticks)
    try:
        validate_chord_track(project)
    except Exception:
        chord.duration_ticks = old_chord_duration
        clip.duration_ticks = old_clip_duration
        validate_chord_track(project)
        raise
    project.touch()
    return chord


def resize_chord_clip(project: Project, clip_id: str, duration_ticks: int) -> ChordClip:
    clip = chord_clip(project, clip_id)
    duration = max(1, int(round(duration_ticks)))
    last_end = max(chord.start_ticks + chord.duration_ticks for chord in clip.chords)
    if duration < last_end:
        raise ValueError("chord clip cannot be shorter than its contained chords")
    clip.duration_ticks = duration
    validate_chord_track(project)
    project.touch()
    return clip


def set_chord_clip_loops(project: Project, clip_id: str, loop_count: int) -> ChordClip:
    clip = chord_clip(project, clip_id)
    count = int(loop_count)
    if not 0 <= count <= 128:
        raise ValueError("chord loop count must be within 0–128")
    clip.loop_count = count
    validate_chord_track(project)
    project.touch()
    return clip


def move_chord_clip(project: Project, clip_id: str, start_ticks: int) -> ChordClip:
    """Move a chord clip horizontally while preserving its loop/cycle contents."""
    clip = chord_clip(project, clip_id)
    start = int(round(start_ticks))
    if start < 0:
        raise ValueError("chord clip start must be non-negative")
    original = clip.start_ticks
    clip.start_ticks = start
    try:
        validate_chord_track(project)
    except Exception:
        clip.start_ticks = original
        validate_chord_track(project)
        raise
    project.touch()
    return clip


def duplicate_chord_clip(project: Project, clip_id: str, start_ticks: int | None = None) -> ChordClip:
    """Deep-copy a chord clip with fresh ids, defaulting immediately after its looped end."""
    source = chord_clip(project, clip_id)
    start = source.start_ticks + source.duration_ticks * (source.loop_count + 1) if start_ticks is None else int(round(start_ticks))
    if start < 0:
        raise ValueError("chord clip duplicate start must be non-negative")
    duplicate = source.model_copy(deep=True)
    duplicate.id = new_id("chordclip")
    duplicate.start_ticks = start
    duplicate.chords = [
        ChordEvent(
            id=new_id("chord"),
            start_ticks=chord.start_ticks,
            duration_ticks=chord.duration_ticks,
            root=chord.root,
            quality=chord.quality,
            bass_pc=chord.bass_pc,
        )
        for chord in sorted(source.chords, key=lambda item: (item.start_ticks, item.id))
    ]
    project.chord_track.clips.append(duplicate)
    try:
        validate_chord_track(project)
    except Exception:
        project.chord_track.clips = [item for item in project.chord_track.clips if item.id != duplicate.id]
        validate_chord_track(project)
        raise
    project.touch()
    return duplicate


def delete_chord_clip(project: Project, clip_id: str) -> bool:
    clip = chord_clip(project, clip_id)
    project.chord_track.clips = [item for item in project.chord_track.clips if item.id != clip.id]
    project.touch()
    return True


def expanded_chord_events(project: Project) -> Iterable[tuple[int, int, ChordEvent]]:
    """Yield absolute-timeline chord events including loop repetitions."""
    for clip in sorted(project.chord_track.clips, key=lambda item: item.start_ticks):
        for repeat in range(clip.loop_count + 1):
            repeat_offset = repeat * clip.duration_ticks
            for chord in sorted(clip.chords, key=lambda item: item.start_ticks):
                start = clip.start_ticks + repeat_offset + chord.start_ticks
                yield start, chord.duration_ticks, chord


def active_chord_at(project: Project, ticks: float) -> ChordEvent | None:
    tick = float(ticks)
    for clip in sorted(project.chord_track.clips, key=lambda item: item.start_ticks):
        cycle = max(1, clip.duration_ticks)
        total = cycle * (clip.loop_count + 1)
        if tick < clip.start_ticks or tick >= clip.start_ticks + total:
            continue
        local = (tick - clip.start_ticks) % cycle
        for chord in sorted(clip.chords, key=lambda item: item.start_ticks):
            if chord.start_ticks <= local < chord.start_ticks + chord.duration_ticks:
                return chord
    return None


def _piano_note(sample_rate: int, midi: int, duration_seconds: float) -> np.ndarray:
    frequency = 440.0 * (2.0 ** ((midi - 69) / 12.0))
    tail = min(1.65, 0.55 + 110.0 / max(55.0, frequency))
    length = max(16, int(round((duration_seconds + tail) * sample_rate)))
    t = np.arange(length, dtype=np.float64) / sample_rate
    result = np.zeros(length, dtype=np.float64)
    # Slight inharmonicity and faster high-harmonic damping are the defining physical
    # behavior of struck piano strings. This is an explicit approximation, not a copy
    # of ACE's proprietary instrument.
    stiffness = 0.00022 * (110.0 / max(55.0, frequency)) ** 1.4
    key_release = min(duration_seconds, max(0.03, duration_seconds))
    release = np.where(t <= key_release, 1.0, np.exp(-(t - key_release) / 0.16))
    attack = 1.0 - np.exp(-t / 0.0045)
    for harmonic in range(1, 9):
        partial = frequency * harmonic * math.sqrt(1.0 + stiffness * harmonic * harmonic)
        if partial > sample_rate * 0.45:
            break
        decay = (1.0 + 2.0 * (110.0 / max(55.0, frequency))) / (harmonic ** 0.78)
        envelope = attack * release * np.exp(-t / decay)
        amplitude = 0.16 / (harmonic ** 1.28)
        result += amplitude * envelope * np.sin(2.0 * np.pi * partial * t)
    peak = float(np.max(np.abs(result))) if len(result) else 0.0
    return (result / peak * 0.23).astype(np.float32) if peak else result.astype(np.float32)


def render_chord_track_audio(project: Project, sample_rate: int = 48000) -> np.ndarray:
    """Render the global chord progression stereo buffer at project-timeline zero.

    The returned buffer is unity chord-track volume; caller applies mute/volume.
    """
    events = list(expanded_chord_events(project))
    if not events:
        return np.zeros((0, 2), dtype=np.float32)
    latest_seconds = 0.0
    rendered_notes: list[tuple[float, float, int]] = []
    for start_ticks, duration_ticks, chord in events:
        start_seconds = project.ticks_to_seconds(start_ticks)
        duration_seconds = max(0.03, project.tick_duration_seconds(start_ticks, duration_ticks))
        latest_seconds = max(latest_seconds, start_seconds + duration_seconds)
        for midi in chord_voicing(chord):
            rendered_notes.append((start_seconds, duration_seconds, midi))
    length = int(math.ceil((latest_seconds + 1.8) * sample_rate)) + 1
    mix = np.zeros((length, 2), dtype=np.float32)
    for start_seconds, duration_seconds, midi in rendered_notes:
        note = _piano_note(sample_rate, midi, duration_seconds)
        offset = int(round(start_seconds * sample_rate))
        end = min(length, offset + len(note))
        if end <= offset:
            continue
        segment = note[:end - offset]
        # Subtle deterministic width without changing mono compatibility.
        spread = (midi % 5 - 2) * 0.025
        mix[offset:end, 0] += segment * (1.0 - max(0.0, spread))
        mix[offset:end, 1] += segment * (1.0 + min(0.0, spread))
    peak = float(np.max(np.abs(mix))) if len(mix) else 0.0
    if peak > 0.82:
        mix *= 0.82 / peak
    return mix
