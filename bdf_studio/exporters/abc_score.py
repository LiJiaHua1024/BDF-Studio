"""Deterministic BDF Studio Project -> ABC notation and Flash lyrics exporter."""
from __future__ import annotations

import math
import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from bdf_studio.core.chords import CHORD_QUALITIES, expanded_chord_events
from bdf_studio.core.midi_clips import visible_midi_notes
from bdf_studio.core.models import ChordEvent, Note, Project, Track, TrackType
from bdf_studio.core.platform_utils import atomic_write_text

# Standard major/minor keys ordered for deterministic matching.
# Tuple: (abc_key, flash_keyscale, tonic_pc, is_minor, prefer_flats, letter_accidentals)
_KEY_SPECS: list[tuple[str, str, int, bool, bool, dict[str, int]]] = [
    ("C", "C major", 0, False, False, {}),
    ("G", "G major", 7, False, False, {"F": 1}),
    ("D", "D major", 2, False, False, {"F": 1, "C": 1}),
    ("A", "A major", 9, False, False, {"F": 1, "C": 1, "G": 1}),
    ("E", "E major", 4, False, False, {"F": 1, "C": 1, "G": 1, "D": 1}),
    ("B", "B major", 11, False, False, {"F": 1, "C": 1, "G": 1, "D": 1, "A": 1}),
    ("F#", "F# major", 6, False, False, {"F": 1, "C": 1, "G": 1, "D": 1, "A": 1, "E": 1}),
    ("F", "F major", 5, False, True, {"B": -1}),
    ("Bb", "B♭ major", 10, False, True, {"B": -1, "E": -1}),
    ("Eb", "E♭ major", 3, False, True, {"B": -1, "E": -1, "A": -1}),
    ("Ab", "A♭ major", 8, False, True, {"B": -1, "E": -1, "A": -1, "D": -1}),
    ("Db", "D♭ major", 1, False, True, {"B": -1, "E": -1, "A": -1, "D": -1, "G": -1}),
    ("Gb", "G♭ major", 6, False, True, {"B": -1, "E": -1, "A": -1, "D": -1, "G": -1, "C": -1}),
    ("Am", "A minor", 9, True, False, {}),
    ("Em", "E minor", 4, True, False, {"F": 1}),
    ("Bm", "B minor", 11, True, False, {"F": 1, "C": 1}),
    ("F#m", "F# minor", 6, True, False, {"F": 1, "C": 1, "G": 1}),
    ("C#m", "C# minor", 1, True, False, {"F": 1, "C": 1, "G": 1, "D": 1}),
    ("G#m", "G# minor", 8, True, False, {"F": 1, "C": 1, "G": 1, "D": 1, "A": 1}),
    ("Dm", "D minor", 2, True, True, {"B": -1}),
    ("Gm", "G minor", 7, True, True, {"B": -1, "E": -1}),
    ("Cm", "C minor", 0, True, True, {"B": -1, "E": -1, "A": -1}),
    ("Fm", "F minor", 5, True, True, {"B": -1, "E": -1, "A": -1, "D": -1}),
    ("Bbm", "B♭ minor", 10, True, True, {"B": -1, "E": -1, "A": -1, "D": -1, "G": -1}),
    ("Ebm", "E♭ minor", 3, True, True, {"B": -1, "E": -1, "A": -1, "D": -1, "G": -1, "C": -1}),
]

_KEY_BY_ABC: dict[str, tuple[str, str, int, bool, bool, dict[str, int]]] = {
    spec[0]: spec for spec in _KEY_SPECS
}

_MAJOR_INTERVALS = {0, 2, 4, 5, 7, 9, 11}
_MINOR_INTERVALS = {0, 2, 3, 5, 7, 8, 10}

# Preferred letter + semitone alteration for each pitch class under sharp/flat key spelling.
_SHARP_SPELLING: list[tuple[str, int]] = [
    ("C", 0), ("C", 1), ("D", 0), ("D", 1), ("E", 0), ("F", 0),
    ("F", 1), ("G", 0), ("G", 1), ("A", 0), ("A", 1), ("B", 0),
]
_FLAT_SPELLING: list[tuple[str, int]] = [
    ("C", 0), ("D", -1), ("D", 0), ("E", -1), ("E", 0), ("F", 0),
    ("G", -1), ("G", 0), ("A", -1), ("A", 0), ("B", -1), ("B", 0),
]
_NATURAL_PC = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}

_SHARP_ROOTS = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]
_FLAT_ROOTS = ["C", "Db", "D", "Eb", "E", "F", "Gb", "G", "Ab", "A", "Bb", "B"]

_CHORD_SUFFIX = {
    "major": "",
    "minor": "m",
    "dominant7": "7",
    "major7": "maj7",
    "minor7": "m7",
    "diminished": "dim",
    "augmented": "aug",
    "sus2": "sus2",
    "sus4": "sus4",
    "major6": "6",
    "minor6": "m6",
    "half_diminished7": "m7b5",
    "diminished7": "dim7",
    "dominant7sus4": "7sus4",
    "add9": "add9",
    "minor_add9": "madd9",
    "dominant9": "9",
    "major9": "maj9",
    "minor9": "m9",
}


def key_accidentals_for_abc(abc_key: str) -> tuple[dict[str, int], bool]:
    """Return key-signature accidental map and flat-preference flag for an ABC key."""
    spec = _KEY_BY_ABC.get(abc_key)
    if spec is None:
        return {}, False
    return dict(spec[5]), spec[4]


def derive_project_key(project: Project, notes: Sequence[Note] = ()) -> tuple[str, str]:
    """Estimate (abc_key, flash_keyscale) from chord progression and melody notes."""
    chords = list(expanded_chord_events(project))
    if chords:
        first_chord = chords[0][2]
        first_minor = "minor" in first_chord.quality
        pc_weights: dict[int, float] = {pc: 0.0 for pc in range(12)}
        for _start, duration, chord in chords:
            dur = max(1.0, float(duration))
            intervals = CHORD_QUALITIES.get(chord.quality, [0, 4, 7])
            for idx, interval in enumerate(intervals):
                pc = (int(chord.root) + interval) % 12
                pc_weights[pc] += dur * (2.0 if idx == 0 else 1.0)
        best_spec = _KEY_SPECS[0]
        best_score = -1e18
        for spec in _KEY_SPECS:
            abc_key, _ks, tonic, is_minor, _pref_flat, _acc = spec
            scale = {(tonic + step) % 12 for step in (_MINOR_INTERVALS if is_minor else _MAJOR_INTERVALS)}
            in_scale = sum(w for pc, w in pc_weights.items() if pc in scale)
            out_scale = sum(w for pc, w in pc_weights.items() if pc not in scale)
            score = in_scale - out_scale * 2.0
            if tonic == first_chord.root and is_minor == first_minor:
                score += max(1.0, float(first_chord.duration_ticks)) * 1.5
            # Prefer simpler key signatures on exact enharmonic ties (e.g. F# vs Gb)
            score -= len(spec[5]) * 0.05
            if score > best_score:
                best_score = score
                best_spec = spec
        return best_spec[0], best_spec[1]

    if notes:
        pc_weights = {pc: 0.0 for pc in range(12)}
        for note in notes:
            pc_weights[int(note.pitch) % 12] += max(1.0, float(note.duration_ticks))
        best_spec = _KEY_SPECS[0]
        best_score = -1e18
        last_pc = int(notes[-1].pitch) % 12
        first_pc = int(notes[0].pitch) % 12
        for spec in _KEY_SPECS:
            _abc_key, _ks, tonic, is_minor, _pref_flat, acc = spec
            scale = {(tonic + step) % 12 for step in (_MINOR_INTERVALS if is_minor else _MAJOR_INTERVALS)}
            score = sum(w for pc, w in pc_weights.items() if pc in scale) - 2.0 * sum(
                w for pc, w in pc_weights.items() if pc not in scale
            )
            score += pc_weights[tonic] * 0.35
            if tonic == last_pc:
                score += 1.0
            if tonic == first_pc:
                score += 0.5
            score -= len(acc) * 0.05
            if score > best_score:
                best_score = score
                best_spec = spec
        return best_spec[0], best_spec[1]

    return "C", "C major"


def chord_to_abc_symbol(chord: ChordEvent, *, prefer_flats: bool = False) -> str:
    """Format a ChordEvent into an ASCII-safe ABC guitar chord annotation."""
    roots = _FLAT_ROOTS if prefer_flats else _SHARP_ROOTS
    root_name = roots[int(chord.root) % 12]
    suffix = _CHORD_SUFFIX.get(chord.quality)
    if suffix is None:
        suffix = chord.quality.replace("♭", "b").replace("♯", "#")
    symbol = f"{root_name}{suffix}"
    if chord.bass_pc is not None and int(chord.bass_pc) % 12 != int(chord.root) % 12:
        symbol = f"{symbol}/{roots[int(chord.bass_pc) % 12]}"
    return symbol.replace("♭", "b").replace("♯", "#").replace('"', "")


def midi_to_abc_note(
    pitch: int,
    bar_accidentals: dict[str, int],
    *,
    key_accidentals: dict[str, int] | None = None,
    prefer_flats: bool = False,
) -> str:
    """Spell a MIDI pitch as an ABC pitch token, mutating bar_accidentals per octave in place."""
    midi = max(0, min(127, int(pitch)))
    pc = midi % 12
    spelling = _FLAT_SPELLING if prefer_flats else _SHARP_SPELLING
    letter, alteration = spelling[pc]
    key_map = key_accidentals or {}

    for candidate_letter, nat_pc in _NATURAL_PC.items():
        matched = False
        for cand_alt in (1, -1, 0):
            if (nat_pc + cand_alt) % 12 != pc:
                continue
            cand_oct = ((midi - cand_alt) // 12) - 5
            oct_key = f"{candidate_letter}:{cand_oct}"
            state_alt = bar_accidentals.get(oct_key, bar_accidentals.get(candidate_letter, key_map.get(candidate_letter, 0)))
            if state_alt == cand_alt and (oct_key in bar_accidentals or candidate_letter in bar_accidentals or candidate_letter in key_map):
                letter = candidate_letter
                alteration = cand_alt
                matched = True
                break
        if matched:
            break

    diatonic_midi = midi - alteration
    octave = (diatonic_midi // 12) - 5  # C4 (60) -> 0 -> 'C'; C5 (72) -> 1 -> 'c'
    oct_key = f"{letter}:{octave}"
    default_alt = bar_accidentals.get(letter, key_map.get(letter, 0))
    active_alt = bar_accidentals.get(oct_key, default_alt)
    prefix = ""
    if alteration != active_alt:
        if alteration == 1:
            prefix = "^"
        elif alteration == -1:
            prefix = "_"
        else:
            prefix = "="
        bar_accidentals[oct_key] = alteration
    elif key_accidentals and oct_key not in bar_accidentals and alteration != key_map.get(letter, 0):
        bar_accidentals[oct_key] = alteration

    if octave <= 0:
        token = letter + ("," * (-octave))
    elif octave == 1:
        token = letter.lower()
    else:
        token = letter.lower() + ("'" * (octave - 1))
    return prefix + token


def _format_length_suffix(units: int) -> str:
    if units <= 1:
        return ""
    return str(int(units))


def _section_label_for_clip(name: str, index: int) -> str:
    cleaned = " ".join(str(name or "").split()).strip("[]")
    if not cleaned or cleaned.lower() in {"vocal clip", "clip", "track"}:
        return f"Verse {index + 1}" if index > 0 else "Verse"
    return cleaned


def export_flash_lyrics(project: Project, *, track_id: str | None = None) -> str:
    """Build section-tagged song lyrics from a vocal track's notes and clips."""
    track = _select_vocal_track(project, track_id)
    if track is None:
        return ""
    notes = track.active_vocal_notes()
    if not notes:
        return ""

    clip_by_id = {clip.id: clip for clip in (track.vocal_clips or []) if not clip.disabled}
    ordered_clips = sorted(clip_by_id.values(), key=lambda c: (int(c.start_ticks), c.id))
    section_notes: list[tuple[str, list[Note]]] = []
    used_note_ids: set[str] = set()

    for idx, clip in enumerate(ordered_clips):
        members = [n for n in notes if n.clip_id == clip.id]
        if members:
            for m in members:
                used_note_ids.add(m.id)
            section_notes.append((_section_label_for_clip(clip.name, idx), members))

    orphans = [n for n in notes if n.id not in used_note_ids]
    if orphans:
        section_notes.append(("Verse" if not section_notes else f"Verse {len(section_notes) + 1}", orphans))

    sections_text: list[str] = []
    beat_ticks = max(1, int(project.ppq))

    for label, group in section_notes:
        lines: list[str] = []
        current_tokens: list[str] = []
        last_end: int | None = None
        for note in sorted(group, key=lambda n: (int(n.start_ticks), int(n.pitch))):
            raw_lyric = str(note.lyric or "").strip()
            if not raw_lyric:
                continue
            if raw_lyric == "-":
                if last_end is not None and int(note.start_ticks) - last_end < beat_ticks:
                    last_end = max(last_end, int(note.end_ticks))
                continue
            gap = (int(note.start_ticks) - last_end) if last_end is not None else 0
            if current_tokens and gap >= beat_ticks:
                lines.append(_join_lyric_tokens(current_tokens))
                current_tokens = []
            current_tokens.append(raw_lyric)
            last_end = int(note.end_ticks)
            if raw_lyric[-1] in "，。！？,.!?":
                lines.append(_join_lyric_tokens(current_tokens))
                current_tokens = []
                last_end = None
        if current_tokens:
            lines.append(_join_lyric_tokens(current_tokens))
        if lines:
            sections_text.append(f"[{label}]\n" + "\n".join(lines))

    return "\n\n".join(sections_text)


def _join_lyric_tokens(tokens: list[str]) -> str:
    parts: list[str] = []
    for tok in tokens:
        clean = tok.strip()
        if not clean:
            continue
        if not parts:
            parts.append(clean)
            continue
        prev = parts[-1]
        prev_ascii = prev[-1].isascii() and prev[-1].isalnum()
        cur_ascii = clean[0].isascii() and clean[0].isalnum()
        if prev_ascii and cur_ascii:
            parts.append(" " + clean)
        else:
            parts.append(clean)
    return "".join(parts)


def _select_vocal_track(project: Project, track_id: str | None = None) -> Track | None:
    if track_id is not None:
        return project.track(track_id)
    for track in project.vocal_tracks():
        if track.active_vocal_notes():
            return track
    vocals = project.vocal_tracks()
    return vocals[0] if vocals else None


def _select_instrument_track(project: Project) -> Track | None:
    for track in project.tracks:
        if track.type in {TrackType.MIDI, TrackType.AI_INSTRUMENT} and not track.mute:
            if any(not clip.disabled and visible_midi_notes(clip) for clip in (track.midi_clips or [])):
                return track
    return None


def _quantize_monophonic_events(
    items: Sequence[tuple[int, int, int]],
    *,
    unit_ticks: float,
    total_units: int,
    warnings: list[str] | None = None,
    voice_label: str = "vocal",
) -> list[tuple[int, int, int]]:
    """Quantize (start_ticks, duration_ticks, pitch) tuples into non-overlapping 16th-unit spans."""
    if not items or unit_ticks <= 0:
        return []
    ordered = sorted(items, key=lambda item: (item[0], -item[2]))
    raw: list[tuple[int, int, int]] = []
    polyphonic_dropped = 0
    for start_ticks, duration_ticks, pitch in ordered:
        u_start = max(0, int(round(start_ticks / unit_ticks)))
        u_dur = max(1, int(round(duration_ticks / unit_ticks)))
        u_end = min(total_units, u_start + u_dur)
        if u_start >= total_units or u_end <= u_start:
            continue
        if raw:
            prev_s, prev_e, prev_p = raw[-1]
            if u_start < prev_e:
                if u_start <= prev_s:
                    # Polyphonic simultaneous notes -> keep the higher note (already sorted -pitch).
                    polyphonic_dropped += 1
                    continue
                raw[-1] = (prev_s, u_start, prev_p)
        raw.append((u_start, u_end, int(pitch)))
    if polyphonic_dropped > 0 and warnings is not None:
        warnings.append(
            f"ABC {voice_label} voice collapsed {polyphonic_dropped} simultaneous polyphonic note(s) by keeping the highest pitch"
        )
    return [item for item in raw if item[1] > item[0]]


def _render_voice_bars(
    *,
    events: list[tuple[int, int, int]],
    bars: list[tuple[int, int]],
    chord_at_unit: dict[int, str],
    key_accidentals: dict[str, int],
    prefer_flats: bool,
    whole_bar_rest_symbol: str = "",
    bar_meters: Sequence[tuple[int, int]] | None = None,
) -> str:
    """Render one voice's bar-by-bar ABC measure strings separated by barlines."""
    # Expand events into an array indexed by unit for exact slicing at bars and chord changes.
    total_units = sum(bar_units for _, bar_units in bars)
    unit_pitch: list[int | None] = [None] * total_units
    unit_is_attack: list[bool] = [False] * total_units
    for start_u, end_u, pitch in events:
        if start_u < total_units:
            unit_is_attack[start_u] = True
            for u in range(start_u, min(end_u, total_units)):
                unit_pitch[u] = pitch

    rendered_bars: list[str] = []
    cursor = 0
    prev_meter = bar_meters[0] if bar_meters else None
    for bar_idx, (_bar_pos, bar_units) in enumerate(bars):
        meter_prefix = ""
        if bar_meters and bar_idx > 0 and bar_meters[bar_idx] != prev_meter:
            num, den = bar_meters[bar_idx]
            meter_prefix = f"[M:{num}/{den}]"
            prev_meter = bar_meters[bar_idx]
        bar_end = cursor + bar_units
        bar_accidentals = dict(key_accidentals)
        bar_chord_offsets = [u for u in range(cursor, bar_end) if u in chord_at_unit]

        if whole_bar_rest_symbol and not bar_chord_offsets and all(unit_pitch[u] is None for u in range(cursor, bar_end)):
            rendered_bars.append(f"{meter_prefix}{whole_bar_rest_symbol}")
            cursor = bar_end
            continue

        pieces: list[str] = []
        u = cursor
        while u < bar_end:
            if u in chord_at_unit:
                pieces.append(f'"{chord_at_unit[u]}"')
            cur_pitch = unit_pitch[u]
            seg_end = u + 1
            while seg_end < bar_end:
                if seg_end in chord_at_unit:
                    break
                if unit_pitch[seg_end] != cur_pitch:
                    break
                if cur_pitch is not None and unit_is_attack[seg_end]:
                    break
                seg_end += 1

            dur = seg_end - u
            if cur_pitch is None:
                pieces.append(f"z{_format_length_suffix(dur)}")
            else:
                token = midi_to_abc_note(
                    cur_pitch,
                    bar_accidentals,
                    key_accidentals=key_accidentals,
                    prefer_flats=prefer_flats,
                )
                tie = ""
                if seg_end < total_units and unit_pitch[seg_end] == cur_pitch and not unit_is_attack[seg_end]:
                    tie = "-"
                pieces.append(f"{token}{_format_length_suffix(dur)}{tie}")
            u = seg_end

        rendered_bars.append(f"{meter_prefix}{''.join(pieces)}")
        cursor = bar_end

    lines: list[str] = []
    for i in range(0, len(rendered_bars), 4):
        chunk = "|".join(rendered_bars[i:i + 4]) + "|"
        lines.append(chunk)
    return "\n".join(lines)


def project_to_abc(
    project: Project,
    *,
    track_id: str | None = None,
    include_chords: bool = True,
    include_ins: bool = False,
) -> dict[str, Any]:
    """Export an BDF Studio Project into ACE-Music-V1-Flash-compatible ABC notation + lyrics."""
    warnings: list[str] = []
    vocal_track = _select_vocal_track(project, track_id)
    vocal_notes = vocal_track.active_vocal_notes() if vocal_track is not None else []
    chord_events = list(expanded_chord_events(project)) if include_chords else []

    ins_track = _select_instrument_track(project) if include_ins else None
    ins_events_raw: list[tuple[int, int, int]] = []
    if ins_track is not None:
        for clip in (ins_track.midi_clips or []):
            if clip.disabled:
                continue
            for mn in visible_midi_notes(clip):
                abs_start = int(clip.start_ticks) + int(mn.start_ticks)
                ins_events_raw.append((abs_start, int(mn.duration_ticks), int(mn.pitch)))

    if not vocal_notes and not chord_events and not ins_events_raw:
        raise ValueError("project has no vocal notes, chords, or instrument notes to export as ABC score")

    max_end_ticks = max(
        [project.duration_ticks()]
        + [int(n.end_ticks) for n in vocal_notes]
        + [int(s + d) for s, d, _c in chord_events]
        + [int(s + d) for s, d, _p in ins_events_raw]
    )
    min_one_bar = Project._signature_bar_ticks(project.ppq, project.signature_at_bar(0))
    max_end_ticks = max(max_end_ticks, min_one_bar)

    bars: list[tuple[int, int]] = []
    bar_meters: list[tuple[int, int]] = []
    bar_idx = 0
    while True:
        bar_start = project.ticks_for_bar(bar_idx)
        if bar_idx > 0 and bar_start >= max_end_ticks:
            break
        sig = project.signature_at_bar(bar_idx)
        bar_ticks = Project._signature_bar_ticks(project.ppq, sig)
        bar_units = max(1, int(round(bar_ticks * 4 / project.ppq)))
        bars.append((bar_start, bar_units))
        bar_meters.append((int(sig.numerator), int(sig.denominator)))
        bar_idx += 1
        if bar_idx >= 1024:
            warnings.append("ABC export capped at 1024 bars")
            break

    unit_ticks = project.ppq / 4.0
    total_units = sum(bar_units for _, bar_units in bars)

    abc_key, flash_keyscale = derive_project_key(project, vocal_notes)
    key_accidentals, prefer_flats = key_accidentals_for_abc(abc_key)

    chord_at_unit: dict[int, str] = {}
    if include_chords and chord_events:
        unknown_qualities: list[str] = []
        chord_collisions = 0
        for start_ticks, _dur_ticks, chord in chord_events:
            if chord.quality not in _CHORD_SUFFIX and chord.quality not in unknown_qualities:
                unknown_qualities.append(str(chord.quality))
            u = max(0, min(total_units - 1, int(round(start_ticks / unit_ticks))))
            symbol = chord_to_abc_symbol(chord, prefer_flats=prefer_flats)
            if u in chord_at_unit and chord_at_unit[u] != symbol:
                chord_collisions += 1
            chord_at_unit[u] = symbol
        if unknown_qualities:
            warnings.append(f"ABC chord export encountered unknown chord quality(ies): {', '.join(unknown_qualities)}")
        if chord_collisions > 0:
            warnings.append(f"ABC chord export collapsed {chord_collisions} chord collision(s) quantized to the same 16th-note grid slot")

    vocal_raw = [(int(n.start_ticks), int(n.duration_ticks), int(n.pitch)) for n in vocal_notes]
    quantized_vocal = _quantize_monophonic_events(vocal_raw, unit_ticks=unit_ticks, total_units=total_units, warnings=warnings, voice_label="vocal")

    quantized_ins = _quantize_monophonic_events(ins_events_raw, unit_ticks=unit_ticks, total_units=total_units, warnings=warnings, voice_label="instrument")
    has_ins_voice = bool(include_ins and quantized_ins)

    init_sig = project.signature_at_bar(0)
    bpm = max(20, int(round(float(project.bpm))))
    safe_title = " ".join(str(project.title or "BDF Studio").splitlines()).strip() or "BDF Studio"

    header_lines = [
        "X:1",
        f"T:{safe_title}",
        f"M:{init_sig.numerator}/{init_sig.denominator}",
        "L:1/16",
        f"Q:1/4={bpm}",
        'V: Vocal clef=treble name="Vocal Melody" snm="Vocal"',
    ]
    if has_ins_voice:
        header_lines.append('V: Ins clef=treble name="Ins Melody" snm="Inst."')
    header_lines.append(f"K:{abc_key}")

    vocal_body = _render_voice_bars(
        events=quantized_vocal,
        bars=bars,
        chord_at_unit=chord_at_unit,
        key_accidentals=key_accidentals,
        prefer_flats=prefer_flats,
        bar_meters=bar_meters,
    )
    body_lines = ["V: Vocal", vocal_body]
    if has_ins_voice:
        ins_body = _render_voice_bars(
            events=quantized_ins,
            bars=bars,
            chord_at_unit={},
            key_accidentals=key_accidentals,
            prefer_flats=prefer_flats,
            whole_bar_rest_symbol="Z",
            bar_meters=bar_meters,
        )
        body_lines.extend(["V: Ins", ins_body])

    abc_text = "\n".join(header_lines + body_lines) + "\n"
    lyrics = export_flash_lyrics(project, track_id=vocal_track.id if vocal_track is not None else None)
    duration_seconds = round(float(project.ticks_to_seconds(max_end_ticks)), 3)

    if len(project.normalized_tempo_map()) > 1:
        warnings.append("Tempo changes were summarized to the initial header BPM for ABC score compatibility")
    if vocal_notes and not lyrics:
        warnings.append("Vocal notes have no lyrics; Flash will generate instrumental or prompt-driven singing unless lyrics are added")

    # Sanity guard for upstream max 600s bound
    if not math.isfinite(duration_seconds) or duration_seconds <= 0.0:
        duration_seconds = 1.0

    return {
        "abc": abc_text,
        "lyrics": lyrics,
        "bpm": bpm,
        "keyscale": flash_keyscale,
        "abc_key": abc_key,
        "timesignature": int(init_sig.numerator),
        "meter": f"{init_sig.numerator}/{init_sig.denominator}",
        "duration_seconds": duration_seconds,
        "bar_count": len(bars),
        "note_count": len(quantized_vocal),
        "chord_count": len(chord_at_unit),
        "track_id": vocal_track.id if vocal_track is not None else None,
        "warnings": warnings,
    }


def export_abc_file(project: Project, output_path: Path, **kwargs: Any) -> tuple[Path, dict[str, Any]]:
    """Export an BDF Studio Project's ABC score atomically to output_path."""
    payload = project_to_abc(project, **kwargs)
    target = Path(output_path)
    atomic_write_text(target, str(payload["abc"]))
    return target, payload


def sanitize_abc_for_test(text: str) -> str:
    """Normalize trailing newlines for deterministic comparisons."""
    return re.sub(r"\r\n?", "\n", text).strip() + "\n"
