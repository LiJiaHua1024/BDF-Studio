"""Unified musical unit parsing, conversion, and human-readable projection for BDF Studio.

Provides a single canonical translation layer between human musical coordinates
(1-based ``bar:beat``, note values like ``1/4`` / ``1/8.`` / ``1/8t``, bars,
beats, seconds, milliseconds, scientific pitch names like ``C4`` / ``F#4``,
chord symbols like ``F#m7/C#``, and time signatures like ``3/4``) and BDF Studio's
internal lossless storage units (integer ticks at ``project.ppq``, seconds across
the piecewise/curved tempo map, and integer MIDI pitches 0-127 with ``C4 = 60``).
"""
from __future__ import annotations

import math
import re
from typing import Any, Literal

from bdf_studio.core.chords import CHORD_QUALITIES, ROOT_NAMES, chord_label
from bdf_studio.core.models import Project, project_master_volume

NOTE_NAMES_SHARP: tuple[str, ...] = (
    "C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B",
)
NOTE_NAMES_FLAT: tuple[str, ...] = (
    "C", "Db", "D", "Eb", "E", "F", "Gb", "G", "Ab", "A", "Bb", "B",
)

_NATURAL_PITCH_CLASS: dict[str, int] = {
    "C": 0,
    "D": 2,
    "E": 4,
    "F": 5,
    "G": 7,
    "A": 9,
    "B": 11,
}

_PITCH_NAME_RE = re.compile(r"^([A-Ga-g])\s*([#♯b♭]{0,2})\s*(-?\d+)$")
_PITCH_CLASS_RE = re.compile(r"^([A-Ga-g])\s*([#♯b♭]{0,2})$")
_BAR_BEAT_RE = re.compile(
    r"^(\d+)\s*:\s*(\d+(?:\.\d+)?)(?:\s*:\s*(\d+(?:\.\d+)?))?$"
)
_BAR_WORD_RE = re.compile(
    r"^(?:bar|measure|m)\s*(\d+)(?:\s*(?:beat|b)\s*(\d+(?:\.\d+)?))?$",
    re.IGNORECASE,
)
_TIME_SIG_RE = re.compile(r"^(\d+)\s*/\s*(\d+)$")
_BARE_NUMBER_RE = re.compile(r"^[+-]?(?:\d+(?:\.\d+)?|\.\d+)$")
_UNIT_NUMBER_RE = re.compile(
    r"^([+-]?(?:\d+(?:\.\d+)?|\.\d+))\s*([a-zA-Z]+)$"
)
_NOTE_FRACTION_RE = re.compile(
    r"^1/(1|2|4|8|16|32|64|128)(\.\.|\.|t)?$",
    re.IGNORECASE,
)

_NOTE_WORD_BASE: dict[str, float] = {
    "whole": 4.0,
    "half": 2.0,
    "quarter": 1.0,
    "eighth": 0.5,
    "sixteenth": 0.25,
    "thirtysecond": 0.125,
    "thirty-second": 0.125,
    "sixtyfourth": 0.0625,
    "sixty-fourth": 0.0625,
}

# Chord quality suffix lookup (case-sensitive pass first so M7 != m7, then lower-case fallback).
_CHORD_SUFFIX_EXACT: dict[str, str] = {
    "": "major",
    "M": "major",
    "maj": "major",
    "major": "major",
    "m": "minor",
    "-": "minor",
    "min": "minor",
    "minor": "minor",
    "7": "dominant7",
    "dom7": "dominant7",
    "dominant7": "dominant7",
    "maj7": "major7",
    "M7": "major7",
    "Δ": "major7",
    "Δ7": "major7",
    "major7": "major7",
    "m7": "minor7",
    "-7": "minor7",
    "min7": "minor7",
    "minor7": "minor7",
    "dim": "diminished",
    "°": "diminished",
    "o": "diminished",
    "diminished": "diminished",
    "aug": "augmented",
    "+": "augmented",
    "augmented": "augmented",
    "sus2": "sus2",
    "sus4": "sus4",
    "sus": "sus4",
    "6": "major6",
    "M6": "major6",
    "maj6": "major6",
    "major6": "major6",
    "m6": "minor6",
    "min6": "minor6",
    "minor6": "minor6",
    "m7b5": "half_diminished7",
    "m7♭5": "half_diminished7",
    "min7b5": "half_diminished7",
    "min7♭5": "half_diminished7",
    "-7b5": "half_diminished7",
    "ø": "half_diminished7",
    "ø7": "half_diminished7",
    "half_diminished7": "half_diminished7",
    "dim7": "diminished7",
    "°7": "diminished7",
    "o7": "diminished7",
    "diminished7": "diminished7",
    "7sus4": "dominant7sus4",
    "7sus": "dominant7sus4",
    "dominant7sus4": "dominant7sus4",
    "add9": "add9",
    "madd9": "minor_add9",
    "minadd9": "minor_add9",
    "m(add9)": "minor_add9",
    "minor_add9": "minor_add9",
    "9": "dominant9",
    "dom9": "dominant9",
    "dominant9": "dominant9",
    "maj9": "major9",
    "M9": "major9",
    "Δ9": "major9",
    "major9": "major9",
    "m9": "minor9",
    "-9": "minor9",
    "min9": "minor9",
    "minor9": "minor9",
}

_CHORD_SUFFIX_LOWER: dict[str, str] = {
    k.lower(): v for k, v in _CHORD_SUFFIX_EXACT.items() if k not in {"M", "M6", "M7", "M9"}
}


def _accidental_shift(acc: str) -> int:
    shift = 0
    for ch in acc:
        if ch in {"#", "♯"}:
            shift += 1
        elif ch in {"b", "♭"}:
            shift -= 1
    return shift


def _ensure_not_bool_number(value: Any, label: str) -> None:
    if isinstance(value, bool):
        raise ValueError(f"{label} must not be a boolean (got {value!r})")


def parse_pitch_to_midi(value: int | str) -> int:
    """Parse a MIDI integer (0-127) or scientific pitch name ('C4'=60, 'F#4'=66, 'Bb3'=58)."""
    _ensure_not_bool_number(value, "pitch")
    if isinstance(value, int):
        if not 0 <= value <= 127:
            raise ValueError(f"MIDI pitch must be in 0..127 (got {value})")
        return int(value)
    if isinstance(value, float):
        if not math.isfinite(value) or not value.is_integer():
            raise ValueError(
                f"pitch must be an integer MIDI number (0..127) or note name like 'C4', 'F#4', 'Bb3' (got {value!r})"
            )
        midi = int(value)
        if not 0 <= midi <= 127:
            raise ValueError(f"MIDI pitch must be in 0..127 (got {midi})")
        return midi
    if not isinstance(value, str):
        raise ValueError(
            f"pitch must be a MIDI integer (0..127) or note name like 'C4', 'F#4', 'Bb3' (got {type(value).__name__})"
        )
    text = value.strip()
    if not text:
        raise ValueError("pitch must not be empty; use a note name like 'C4' or MIDI integer 0..127")
    if re.fullmatch(r"[+-]?\d+", text):
        midi = int(text)
        if not 0 <= midi <= 127:
            raise ValueError(f"MIDI pitch must be in 0..127 (got {midi})")
        return midi
    match = _PITCH_NAME_RE.fullmatch(text)
    if not match:
        raise ValueError(
            f"invalid pitch {value!r}; expected note name like 'C4', 'F#4', 'Bb3' (C4=60) or MIDI integer 0..127"
        )
    letter, acc, octave_str = match.group(1).upper(), match.group(2), match.group(3)
    octave = int(octave_str)
    midi = (octave + 1) * 12 + _NATURAL_PITCH_CLASS[letter] + _accidental_shift(acc)
    if not 0 <= midi <= 127:
        raise ValueError(f"pitch {value!r} resolves to MIDI {midi}, outside valid range 0..127")
    return midi


def midi_to_pitch_name(midi: int | float, *, prefer_flats: bool = False) -> str:
    """Format a MIDI pitch number as scientific pitch notation with C4 = 60."""
    _ensure_not_bool_number(midi, "midi")
    value = float(midi)
    if not math.isfinite(value):
        raise ValueError(f"MIDI pitch must be finite (got {midi!r})")
    rounded = int(round(value))
    if not 0 <= rounded <= 127:
        raise ValueError(f"MIDI pitch must be in 0..127 (got {rounded})")
    names = NOTE_NAMES_FLAT if prefer_flats else NOTE_NAMES_SHARP
    octave = (rounded // 12) - 1
    return f"{names[rounded % 12]}{octave}"


def parse_pitch_class(value: int | str) -> int:
    """Parse a pitch class 0..11 or note letter like 'C', 'F#', 'Bb'."""
    _ensure_not_bool_number(value, "pitch_class")
    if isinstance(value, int):
        if not 0 <= value <= 11:
            raise ValueError(f"pitch class must be in 0..11 (got {value})")
        return int(value)
    if isinstance(value, float) and math.isfinite(value) and value.is_integer():
        pc = int(value)
        if not 0 <= pc <= 11:
            raise ValueError(f"pitch class must be in 0..11 (got {pc})")
        return pc
    if not isinstance(value, str):
        raise ValueError(
            f"pitch class must be an integer 0..11 or note name like 'C', 'F#', 'Bb' (got {type(value).__name__})"
        )
    text = value.strip()
    if re.fullmatch(r"\d+", text):
        pc = int(text)
        if not 0 <= pc <= 11:
            raise ValueError(f"pitch class must be in 0..11 (got {pc})")
        return pc
    match = _PITCH_CLASS_RE.fullmatch(text)
    if not match:
        raise ValueError(
            f"invalid pitch class {value!r}; expected note name like 'C', 'F#', 'Bb' or integer 0..11"
        )
    letter, acc = match.group(1).upper(), match.group(2)
    return (_NATURAL_PITCH_CLASS[letter] + _accidental_shift(acc)) % 12


def parse_chord_symbol(text: str) -> tuple[int, str, int | None]:
    """Parse a chord symbol like 'C', 'Am7', 'F#m7/C#', 'Dm7b5', 'G7sus4' -> (root_pc, quality, bass_pc)."""
    if not isinstance(text, str) or not text.strip():
        raise ValueError("chord symbol must be a non-empty string like 'C', 'Am7', or 'F#m7/C#'")
    raw = text.strip()
    bass_pc: int | None = None
    if "/" in raw:
        parts = raw.split("/")
        if len(parts) != 2 or not parts[0].strip() or not parts[1].strip():
            raise ValueError(f"invalid slash chord {text!r}; expected format like 'C/G' or 'F#m7/C#'")
        main_part, bass_part = parts[0].strip(), parts[1].strip()
        bass_pc = parse_pitch_class(bass_part)
    else:
        main_part = raw

    root_match = re.match(r"^([A-Ga-g])([#♯b♭]{0,2})(.*)$", main_part)
    if not root_match:
        raise ValueError(
            f"invalid chord symbol {text!r}; expected root A-G plus quality like 'C', 'Am7', 'F#m7/C#'"
        )
    root_pc = (
        _NATURAL_PITCH_CLASS[root_match.group(1).upper()]
        + _accidental_shift(root_match.group(2))
    ) % 12
    suffix = root_match.group(3).strip()
    quality = _CHORD_SUFFIX_EXACT.get(suffix)
    if quality is None:
        quality = _CHORD_SUFFIX_LOWER.get(suffix.lower())
    if quality is None:
        supported = ", ".join(sorted(CHORD_QUALITIES))
        raise ValueError(
            f"unsupported chord quality {suffix!r} in {text!r}; supported qualities: {supported}"
        )
    return root_pc, quality, bass_pc


def format_chord_symbol(root: int, quality: str, bass_pc: int | None = None) -> str:
    """Format canonical chord fields using BDF Studio's standard chord label."""
    from bdf_studio.core.models import ChordEvent

    return chord_label(
        ChordEvent(
            start_ticks=0,
            root=int(root) % 12,
            quality=quality,
            bass_pc=bass_pc,
            duration_ticks=480,
        )
    )


def parse_time_signature(value: str | dict[str, Any]) -> tuple[int, int]:
    """Parse a time signature from '4/4', '3/4', '6/8', or {'numerator': 3, 'denominator': 4}."""
    if isinstance(value, dict):
        if "numerator" not in value or "denominator" not in value:
            raise ValueError("time signature object must contain 'numerator' and 'denominator'")
        num, den = value["numerator"], value["denominator"]
        _ensure_not_bool_number(num, "numerator")
        _ensure_not_bool_number(den, "denominator")
        num_i, den_i = int(num), int(den)
    elif isinstance(value, str):
        match = _TIME_SIG_RE.fullmatch(value.strip())
        if not match:
            raise ValueError(f"invalid time signature {value!r}; expected format like '4/4', '3/4', '6/8'")
        num_i, den_i = int(match.group(1)), int(match.group(2))
    else:
        raise ValueError(
            f"time signature must be a string like '3/4' or object {{numerator, denominator}} (got {type(value).__name__})"
        )
    if not 1 <= num_i <= 32:
        raise ValueError(f"time signature numerator must be in 1..32 (got {num_i})")
    if not 1 <= den_i <= 32 or (den_i & (den_i - 1)) != 0:
        raise ValueError(f"time signature denominator must be a power of two in 1..32 (got {den_i})")
    return num_i, den_i


def _bar_beat_to_ticks(
    project: Project,
    bar: int,
    beat: float,
    subdivision: float | None = None,
) -> int:
    if bar < 1:
        raise ValueError(f"1-based bar number must be >= 1 (got {bar}; first bar is '1:1')")
    if beat < 1.0:
        raise ValueError(f"1-based beat number must be >= 1 (got {beat:g}; first beat is '{bar}:1')")
    bar_idx = bar - 1
    sig = project.signature_at_bar(bar_idx)
    if beat >= sig.numerator + 1.0 - 1e-9:
        raise ValueError(
            f"beat {beat:g} is out of range for bar {bar} ({sig.numerator}/{sig.denominator}; "
            f"valid beats are 1 to <{sig.numerator + 1})"
        )
    bar_start = project.ticks_for_bar(bar_idx)
    unit = project.ppq * 4.0 / sig.denominator
    ticks = bar_start + (beat - 1.0) * unit
    if subdivision is not None:
        if subdivision < 1.0 or subdivision >= 5.0 - 1e-9:
            raise ValueError(
                f"16th-note subdivision must be in [1, 5) (got {subdivision:g}; e.g. '{bar}:1:1'..'{bar}:1:4')"
            )
        ticks += (subdivision - 1.0) * (unit / 4.0)
    return int(round(ticks))


def parse_position_to_ticks(
    value: int | float | str,
    project: Project,
    *,
    default_unit: Literal["ticks", "seconds"] = "ticks",
    allow_negative: bool = False,
) -> int:
    """Parse any musical/physical timeline position into integer project ticks.

    Supported formats:
    - 1-based bar:beat[:sub]: ``'1:1'``, ``'3:2.5'``, ``'3:2:3'``, ``'bar 5'``, ``'bar 5 beat 2'``
    - Physical time (mapped through ``project.tempo_map``): ``'12.5s'``, ``'500ms'``
    - Explicit ticks: ``'960t'``, ``'960 ticks'``
    - Quarter-note beats from song start: ``'4b'``, ``'4 beats'``
    - Bare numbers / numeric strings: interpreted according to ``default_unit`` (default ``ticks``)
    """
    _ensure_not_bool_number(value, "position")
    result: int
    if isinstance(value, (int, float)):
        num = float(value)
        if not math.isfinite(num):
            raise ValueError(f"position must be finite (got {value!r})")
        if default_unit == "seconds":
            result = project.seconds_to_ticks(num)
        else:
            result = int(round(num))
    elif isinstance(value, str):
        text = value.strip()
        if not text:
            raise ValueError(
                "position must not be empty; use 1-based 'bar:beat' like '1:1', '3:2.5', '12.5s', or ticks"
            )
        m_bb = _BAR_BEAT_RE.fullmatch(text)
        if m_bb:
            bar = int(m_bb.group(1))
            beat = float(m_bb.group(2))
            sub = float(m_bb.group(3)) if m_bb.group(3) is not None else None
            result = _bar_beat_to_ticks(project, bar, beat, sub)
        else:
            m_bw = _BAR_WORD_RE.fullmatch(text)
            if m_bw:
                bar = int(m_bw.group(1))
                beat = float(m_bw.group(2)) if m_bw.group(2) is not None else 1.0
                result = _bar_beat_to_ticks(project, bar, beat)
            elif _BARE_NUMBER_RE.fullmatch(text):
                num = float(text)
                if default_unit == "seconds":
                    result = project.seconds_to_ticks(num)
                else:
                    result = int(round(num))
            else:
                m_unit = _UNIT_NUMBER_RE.fullmatch(text)
                if not m_unit:
                    raise ValueError(
                        f"invalid position {value!r}; expected 'bar:beat' (e.g. '3:1', '3:2.5'), "
                        f"'12.5s', '500ms', '4 beats', '960t', or a number"
                    )
                num = float(m_unit.group(1))
                unit = m_unit.group(2).lower()
                if unit in {"t", "tick", "ticks"}:
                    result = int(round(num))
                elif unit in {"s", "sec", "secs", "second", "seconds"}:
                    result = project.seconds_to_ticks(num)
                elif unit in {"ms", "msec", "millisecond", "milliseconds"}:
                    result = project.seconds_to_ticks(num / 1000.0)
                elif unit in {"b", "q", "beat", "beats"}:
                    result = int(round(num * project.ppq))
                elif unit in {"bar", "bars", "measure", "measures"}:
                    bar_int = int(math.floor(num))
                    frac = num - bar_int
                    if bar_int < 1:
                        raise ValueError(f"1-based bar position must be >= 1 (got {value!r})")
                    bar_start = project.ticks_for_bar(bar_int - 1)
                    bar_len = project.bar_ticks_at(bar_start)
                    result = int(round(bar_start + frac * bar_len))
                else:
                    raise ValueError(
                        f"unsupported position unit {m_unit.group(2)!r} in {value!r}; "
                        f"use 'bar:beat' (e.g. '3:1'), 's', 'ms', 'beats', or 't'"
                    )
    else:
        raise ValueError(
            f"position must be a string like '3:1' or '12.5s' or a number (got {type(value).__name__})"
        )

    if not allow_negative and result < 0:
        raise ValueError(f"position must be nonnegative (got {value!r} -> {result} ticks)")
    return result


def parse_position_to_seconds(
    value: int | float | str,
    project: Project,
    *,
    default_unit: Literal["seconds", "ticks"] = "seconds",
    allow_negative: bool = False,
) -> float:
    """Parse any musical/physical timeline position into exact seconds."""
    _ensure_not_bool_number(value, "position")
    if isinstance(value, (int, float)) and default_unit == "seconds":
        sec = float(value)
        if not math.isfinite(sec):
            raise ValueError(f"position must be finite (got {value!r})")
        if not allow_negative and sec < 0.0:
            raise ValueError(f"position must be nonnegative (got {sec}s)")
        return sec
    if isinstance(value, str):
        text = value.strip()
        if _BARE_NUMBER_RE.fullmatch(text) and default_unit == "seconds":
            sec = float(text)
            if not allow_negative and sec < 0.0:
                raise ValueError(f"position must be nonnegative (got {sec}s)")
            return sec
        m_unit = _UNIT_NUMBER_RE.fullmatch(text)
        if m_unit:
            num = float(m_unit.group(1))
            unit = m_unit.group(2).lower()
            if unit in {"s", "sec", "secs", "second", "seconds"}:
                if not allow_negative and num < 0.0:
                    raise ValueError(f"position must be nonnegative (got {num}s)")
                return num
            if unit in {"ms", "msec", "millisecond", "milliseconds"}:
                sec = num / 1000.0
                if not allow_negative and sec < 0.0:
                    raise ValueError(f"position must be nonnegative (got {sec}s)")
                return sec
    ticks = parse_position_to_ticks(
        value, project, default_unit=default_unit, allow_negative=allow_negative
    )
    return float(project.ticks_to_seconds(ticks))


def _bars_span_to_ticks(project: Project, bars: float, start_ticks: int) -> int:
    if bars < 0.0:
        raise ValueError(f"bar duration must be nonnegative (got {bars})")
    if bars == 0.0:
        return 0
    whole_bars = int(math.floor(bars))
    frac = bars - whole_bars
    cursor = max(0, int(start_ticks))
    total = 0.0
    for _ in range(whole_bars):
        span = float(project.bar_ticks_at(cursor))
        total += span
        cursor += int(round(span))
    if frac > 0.0:
        total += frac * float(project.bar_ticks_at(cursor))
    return int(round(total))


def _parse_single_duration_to_ticks(
    token: str,
    project: Project,
    *,
    start_ticks: int,
    default_unit: Literal["ticks", "seconds"],
) -> int:
    text = token.strip()
    if not text:
        raise ValueError("duration segment must not be empty")

    # 1. Fractional note values: 1/1, 1/2, 1/4, 1/8, 1/16, 1/32, 1/64, 1/128 (+ . / .. / t)
    m_frac = _NOTE_FRACTION_RE.fullmatch(text)
    if m_frac:
        denom = int(m_frac.group(1))
        mod = (m_frac.group(2) or "").lower()
        beats = 4.0 / denom
        if mod == ".":
            beats *= 1.5
        elif mod == "..":
            beats *= 1.75
        elif mod == "t":
            beats *= 2.0 / 3.0
        return int(round(beats * project.ppq))

    # 2. Named note values: "quarter", "dotted quarter", "eighth triplet", etc.
    lowered = re.sub(r"\s+", " ", text.lower())
    dotted = False
    triplet = False
    if lowered.startswith("dotted "):
        dotted = True
        lowered = lowered[len("dotted "):].strip()
    if lowered.endswith(" triplet"):
        triplet = True
        lowered = lowered[:-len(" triplet")].strip()
    if lowered.endswith(" note"):
        lowered = lowered[:-len(" note")].strip()
    if lowered in _NOTE_WORD_BASE:
        beats = _NOTE_WORD_BASE[lowered]
        if dotted:
            beats *= 1.5
        if triplet:
            beats *= 2.0 / 3.0
        return int(round(beats * project.ppq))

    # 3. Bare number -> default_unit
    if _BARE_NUMBER_RE.fullmatch(text):
        num = float(text)
        if default_unit == "seconds":
            return project.seconds_to_ticks_from(start_ticks, num)
        return int(round(num))

    # 4. Number + unit: bars, beats, s, ms, t
    m_unit = _UNIT_NUMBER_RE.fullmatch(text)
    if m_unit:
        num = float(m_unit.group(1))
        unit = m_unit.group(2).lower()
        if unit in {"t", "tick", "ticks"}:
            return int(round(num))
        if unit in {"b", "q", "beat", "beats"}:
            return int(round(num * project.ppq))
        if unit in {"bar", "bars", "measure", "measures"}:
            return _bars_span_to_ticks(project, num, start_ticks)
        if unit in {"s", "sec", "secs", "second", "seconds"}:
            return project.seconds_to_ticks_from(start_ticks, num)
        if unit in {"ms", "msec", "millisecond", "milliseconds"}:
            return project.seconds_to_ticks_from(start_ticks, num / 1000.0)
        raise ValueError(
            f"unsupported duration unit {m_unit.group(2)!r} in {token!r}; "
            f"use note values ('1/4', '1/8.', '1/8t'), '2 beats', '1 bar', '2.5s', '250ms', or '480t'"
        )

    raise ValueError(
        f"invalid duration {token!r}; expected note value ('1/4', '1/8.', '1/8t'), "
        f"'2 beats', '1 bar', '2.5s', '250ms', '480t', or a number"
    )


def parse_duration_to_ticks(
    value: int | float | str,
    project: Project,
    *,
    start_ticks: int = 0,
    default_unit: Literal["ticks", "seconds"] = "ticks",
    allow_zero: bool = False,
) -> int:
    """Parse a musical or physical duration into integer project ticks."""
    _ensure_not_bool_number(value, "duration")
    if isinstance(value, (int, float)):
        num = float(value)
        if not math.isfinite(num):
            raise ValueError(f"duration must be finite (got {value!r})")
        ticks = (
            project.seconds_to_ticks_from(start_ticks, num)
            if default_unit == "seconds"
            else int(round(num))
        )
    elif isinstance(value, str):
        text = value.strip()
        if not text:
            raise ValueError(
                "duration must not be empty; use note values like '1/4', '1/8.', '2 beats', '1 bar', or '2.5s'"
            )
        if "+" in text:
            cursor = max(0, int(start_ticks))
            total = 0
            for part in text.split("+"):
                seg = _parse_single_duration_to_ticks(
                    part, project, start_ticks=cursor, default_unit=default_unit
                )
                if seg < 0:
                    raise ValueError(f"duration segment must be nonnegative (got {part!r})")
                total += seg
                cursor += seg
            ticks = total
        else:
            ticks = _parse_single_duration_to_ticks(
                text, project, start_ticks=start_ticks, default_unit=default_unit
            )
    else:
        raise ValueError(
            f"duration must be a string like '1/4', '2 beats', '1 bar', '2.5s' or a number (got {type(value).__name__})"
        )

    if allow_zero:
        if ticks < 0:
            raise ValueError(f"duration must be nonnegative (got {value!r} -> {ticks} ticks)")
    elif ticks <= 0:
        raise ValueError(f"duration must be positive (got {value!r} -> {ticks} ticks)")
    return ticks


def parse_duration_to_seconds(
    value: int | float | str,
    project: Project,
    *,
    start_ticks: int = 0,
    default_unit: Literal["seconds", "ticks"] = "seconds",
    allow_zero: bool = False,
) -> float:
    """Parse a musical or physical duration into exact seconds."""
    _ensure_not_bool_number(value, "duration")
    if isinstance(value, (int, float)) and default_unit == "seconds":
        sec = float(value)
        if not math.isfinite(sec):
            raise ValueError(f"duration must be finite (got {value!r})")
        if allow_zero:
            if sec < 0.0:
                raise ValueError(f"duration must be nonnegative (got {sec}s)")
        elif sec <= 0.0:
            raise ValueError(f"duration must be positive (got {sec}s)")
        return sec
    if isinstance(value, str) and "+" not in value:
        text = value.strip()
        if _BARE_NUMBER_RE.fullmatch(text) and default_unit == "seconds":
            sec = float(text)
            if (allow_zero and sec < 0.0) or (not allow_zero and sec <= 0.0):
                raise ValueError(f"duration must be {'nonnegative' if allow_zero else 'positive'} (got {sec}s)")
            return sec
        m_unit = _UNIT_NUMBER_RE.fullmatch(text)
        if m_unit:
            num = float(m_unit.group(1))
            unit = m_unit.group(2).lower()
            if unit in {"s", "sec", "secs", "second", "seconds"}:
                if (allow_zero and num < 0.0) or (not allow_zero and num <= 0.0):
                    raise ValueError(f"duration must be {'nonnegative' if allow_zero else 'positive'} (got {num}s)")
                return num
            if unit in {"ms", "msec", "millisecond", "milliseconds"}:
                sec = num / 1000.0
                if (allow_zero and sec < 0.0) or (not allow_zero and sec <= 0.0):
                    raise ValueError(f"duration must be {'nonnegative' if allow_zero else 'positive'} (got {sec}s)")
                return sec
    ticks = parse_duration_to_ticks(
        value,
        project,
        start_ticks=start_ticks,
        default_unit=default_unit,
        allow_zero=allow_zero,
    )
    return float(project.tick_duration_seconds(start_ticks, ticks))


def parse_delta_ticks(
    value: int | float | str,
    project: Project,
    *,
    reference_ticks: int = 0,
) -> int:
    """Parse a signed tick offset such as '+1 bar', '-2 beats', '+1/4', '-0.5s', or -480."""
    _ensure_not_bool_number(value, "delta")
    if isinstance(value, (int, float)):
        num = float(value)
        if not math.isfinite(num):
            raise ValueError(f"delta must be finite (got {value!r})")
        return int(round(num))
    if not isinstance(value, str):
        raise ValueError(
            f"delta must be a signed integer or string like '+1 bar', '-2 beats', '+1/4', '-480t' (got {type(value).__name__})"
        )
    text = value.strip()
    if not text:
        raise ValueError("delta must not be empty")
    sign = 1
    if text.startswith("-"):
        sign = -1
        body = text[1:].strip()
    elif text.startswith("+"):
        body = text[1:].strip()
    else:
        body = text
    magnitude = parse_duration_to_ticks(
        body, project, start_ticks=max(0, int(reference_ticks)), default_unit="ticks", allow_zero=True
    )
    return sign * magnitude


def format_ticks_bar_beat(ticks: int | float, project: Project) -> str:
    """Format an absolute tick position as 1-based 'bar:beat' (with fractional beat when off-beat)."""
    tick_val = max(0.0, float(ticks))
    bar_idx = project.bar_at_tick(tick_val)
    bar_start = project.ticks_for_bar(bar_idx)
    unit = project.beat_unit_ticks_at(bar_start)
    beat = 1.0 + max(0.0, tick_val - bar_start) / max(1e-9, unit)
    nearest = round(beat)
    if abs(beat - nearest) < 1e-6:
        return f"{bar_idx + 1}:{int(nearest)}"
    beat_str = f"{beat:.4f}".rstrip("0").rstrip(".")
    return f"{bar_idx + 1}:{beat_str}"


def format_duration_musical(duration_ticks: int, project: Project) -> str:
    """Format a tick duration as a concise musical label when it matches a clean subdivision."""
    ppq = max(1, int(project.ppq))
    ratio = duration_ticks / ppq
    known: tuple[tuple[float, str], ...] = (
        (4.0, "1/1"),
        (3.0, "1/2."),
        (2.0, "1/2"),
        (1.5, "1/4."),
        (1.0, "1/4"),
        (2.0 / 3.0, "1/4t"),
        (0.75, "1/8."),
        (0.5, "1/8"),
        (1.0 / 3.0, "1/8t"),
        (0.375, "1/16."),
        (0.25, "1/16"),
        (1.0 / 6.0, "1/16t"),
        (0.125, "1/32"),
    )
    for target, label in known:
        if abs(ratio - target) < 1e-4:
            return label
    beats_str = f"{ratio:.3f}".rstrip("0").rstrip(".")
    return f"{beats_str} beats"


def normalize_note_item(
    raw: dict[str, Any],
    project: Project,
    *,
    cursor_ticks: int,
) -> tuple[dict[str, Any] | None, int]:
    """Normalize one note or rest item into a canonical Note create payload plus next cursor_ticks.

    Supports:
    - Rest entries: ``{"rest": "1/8"}`` or ``{"rest": true, "duration": "1/4"}``
    - Sequential writing: omit ``start`` / ``start_ticks`` to place immediately at ``cursor_ticks``
    - Unified position/duration/pitch: ``start``/``start_ticks``, ``duration``/``duration_ticks``/``end``/``end_ticks``,
      ``pitch`` as scientific note name (``'C4'``, ``'F#4'``) or MIDI int (0-127)
    """
    if not isinstance(raw, dict):
        raise ValueError(f"each note item must be an object (got {type(raw).__name__})")
    item = dict(raw)

    # Rest support
    if "rest" in item and item["rest"] not in (None, False, ""):
        rest_val = item.pop("rest")
        if "start_ticks" in item and "start" in item:
            raise ValueError("rest entry: specify either 'start' or 'start_ticks', not both")
        if "start" in item or "start_ticks" in item:
            raw_start = item.pop("start_ticks") if "start_ticks" in item else item.pop("start")
            start_t = parse_position_to_ticks(raw_start, project)
        else:
            start_t = cursor_ticks
        if isinstance(rest_val, bool):
            if "duration_ticks" in item and "duration" in item:
                raise ValueError("rest entry: specify either 'duration' or 'duration_ticks', not both")
            dur_raw = item.pop("duration_ticks", item.pop("duration", None))
            if dur_raw is None:
                raise ValueError("rest entry with rest=true requires 'duration' (e.g. {'rest': true, 'duration': '1/8'})")
        else:
            if "duration_ticks" in item or "duration" in item:
                raise ValueError(
                    "rest entry: specify duration inside 'rest' (e.g. {'rest': '1/8'}) or use {'rest': true, 'duration': '1/8'}, not both"
                )
            dur_raw = rest_val
        rest_ticks = parse_duration_to_ticks(dur_raw, project, start_ticks=start_t)
        return None, start_t + rest_ticks
    item.pop("rest", None)

    # Position: prefer explicit start_ticks or start, otherwise auto-advance from cursor_ticks
    if "start_ticks" in item and "start" in item:
        raise ValueError("specify either 'start' or 'start_ticks' on a note, not both")
    if "start_ticks" in item:
        start_ticks = parse_position_to_ticks(item.pop("start_ticks"), project)
    elif "start" in item:
        start_ticks = parse_position_to_ticks(item.pop("start"), project)
    else:
        start_ticks = cursor_ticks

    # Duration: duration_ticks | duration | end_ticks | end
    has_dur = "duration_ticks" in item or "duration" in item
    has_end = "end_ticks" in item or "end" in item
    if "duration_ticks" in item and "duration" in item:
        raise ValueError("specify either 'duration' or 'duration_ticks' on a note, not both")
    if has_dur and has_end:
        raise ValueError("specify duration or end on a note, not both")
    if "duration_ticks" in item:
        duration_ticks = parse_duration_to_ticks(
            item.pop("duration_ticks"), project, start_ticks=start_ticks
        )
    elif "duration" in item:
        duration_ticks = parse_duration_to_ticks(
            item.pop("duration"), project, start_ticks=start_ticks
        )
    elif has_end:
        raw_end = item.pop("end_ticks", item.pop("end", None))
        end_ticks = parse_position_to_ticks(raw_end, project)
        duration_ticks = end_ticks - start_ticks
        if duration_ticks <= 0:
            raise ValueError(
                f"note end ({raw_end!r} -> {end_ticks} ticks) must be greater than start ({start_ticks} ticks)"
            )
    else:
        raise ValueError(
            "note requires 'duration' (e.g. '1/4', '1/8.', '2 beats') or 'duration_ticks'"
        )

    if "pitch" not in item:
        raise ValueError("note requires 'pitch' (e.g. 'C4', 'F#4', or MIDI integer 0..127)")
    item["pitch"] = parse_pitch_to_midi(item["pitch"])
    item["start_ticks"] = start_ticks
    item["duration_ticks"] = duration_ticks
    return item, start_ticks + duration_ticks


def parse_clip_local_position_to_ticks(
    value: int | float | str,
    project: Project,
    clip_start_ticks: int,
    *,
    default_unit: Literal["ticks", "seconds"] = "ticks",
) -> int:
    """Parse a clip-local position (relative to clip start) using the meter/tempo active at clip_start_ticks."""
    _ensure_not_bool_number(value, "position")
    anchor = max(0, int(clip_start_ticks))
    if isinstance(value, (int, float)):
        num = float(value)
        if not math.isfinite(num):
            raise ValueError(f"position must be finite (got {value!r})")
        result = project.seconds_to_ticks_from(anchor, num) if default_unit == "seconds" else int(round(num))
    elif isinstance(value, str):
        text = value.strip()
        if not text:
            raise ValueError("clip-local position must not be empty")
        m_bb = _BAR_BEAT_RE.fullmatch(text)
        m_bw = _BAR_WORD_RE.fullmatch(text) if not m_bb else None
        if m_bb or m_bw:
            if m_bb:
                local_bar = int(m_bb.group(1))
                beat = float(m_bb.group(2))
                sub = float(m_bb.group(3)) if m_bb.group(3) is not None else None
            else:
                assert m_bw is not None
                local_bar = int(m_bw.group(1))
                beat = float(m_bw.group(2)) if m_bw.group(2) is not None else 1.0
                sub = None
            if local_bar < 1:
                raise ValueError(f"1-based clip-local bar number must be >= 1 (got {local_bar}; clip start is '1:1')")
            base_bar_idx = project.bar_at_tick(anchor)
            base_bar_start = project.ticks_for_bar(base_bar_idx)
            abs_ticks = _bar_beat_to_ticks(project, base_bar_idx + local_bar, beat, sub)
            result = abs_ticks - base_bar_start
        elif _BARE_NUMBER_RE.fullmatch(text):
            num = float(text)
            result = project.seconds_to_ticks_from(anchor, num) if default_unit == "seconds" else int(round(num))
        else:
            m_unit = _UNIT_NUMBER_RE.fullmatch(text)
            if not m_unit:
                raise ValueError(
                    f"invalid clip-local position {value!r}; expected '1:1', '2:1', '1.5s', '2 beats', '480t', or ticks"
                )
            num = float(m_unit.group(1))
            unit = m_unit.group(2).lower()
            if unit in {"t", "tick", "ticks"}:
                result = int(round(num))
            elif unit in {"s", "sec", "secs", "second", "seconds"}:
                result = project.seconds_to_ticks_from(anchor, num)
            elif unit in {"ms", "msec", "millisecond", "milliseconds"}:
                result = project.seconds_to_ticks_from(anchor, num / 1000.0)
            elif unit in {"b", "q", "beat", "beats"}:
                result = int(round(num * project.ppq))
            elif unit in {"bar", "bars", "measure", "measures"}:
                if num < 1.0:
                    raise ValueError(f"1-based clip-local bar position must be >= 1 (got {value!r})")
                result = _bars_span_to_ticks(project, num - 1.0, anchor)
            else:
                raise ValueError(f"unsupported clip-local position unit {m_unit.group(2)!r} in {value!r}")
    else:
        raise ValueError(f"position must be a string or number (got {type(value).__name__})")

    if result < 0:
        raise ValueError(f"clip-local position must be nonnegative (got {value!r} -> {result} ticks)")
    return result


def normalize_clip_local_note_sequence(
    notes: list[dict[str, Any]],
    project: Project,
    clip_start_ticks: int = 0,
) -> list[dict[str, Any]]:
    """Expand clip-local MIDI notes/rests using the meter and tempo active at clip_start_ticks."""
    if not isinstance(notes, list):
        raise ValueError("notes must be a list of note objects")
    anchor = max(0, int(clip_start_ticks))
    cursor = 0
    normalized: list[dict[str, Any]] = []
    for index, raw in enumerate(notes):
        if not isinstance(raw, dict):
            raise ValueError(f"notes[{index}]: each note item must be an object")
        item = dict(raw)
        try:
            if "rest" in item and item["rest"] not in (None, False, ""):
                rest_val = item.pop("rest")
                if "start_ticks" in item and "start" in item:
                    raise ValueError("rest entry: specify either 'start' or 'start_ticks', not both")
                if "start_ticks" in item or "start" in item:
                    raw_start = item.pop("start_ticks") if "start_ticks" in item else item.pop("start")
                    start_local = parse_clip_local_position_to_ticks(raw_start, project, anchor)
                else:
                    start_local = cursor
                if isinstance(rest_val, bool):
                    if "duration_ticks" in item and "duration" in item:
                        raise ValueError("rest entry: specify either 'duration' or 'duration_ticks', not both")
                    dur_raw = item.pop("duration_ticks", item.pop("duration", None))
                    if dur_raw is None:
                        raise ValueError("rest entry with rest=true requires 'duration'")
                else:
                    if "duration_ticks" in item or "duration" in item:
                        raise ValueError(
                            "rest entry: specify duration inside 'rest' (e.g. {'rest': '1/8'}) or use {'rest': true, 'duration': '1/8'}, not both"
                        )
                    dur_raw = rest_val
                rest_ticks = parse_duration_to_ticks(dur_raw, project, start_ticks=anchor + start_local)
                cursor = start_local + rest_ticks
                continue
            item.pop("rest", None)

            if "start_ticks" in item and "start" in item:
                raise ValueError("specify either 'start' or 'start_ticks' on a note, not both")
            if "start_ticks" in item:
                start_local = parse_clip_local_position_to_ticks(item.pop("start_ticks"), project, anchor)
            elif "start" in item:
                start_local = parse_clip_local_position_to_ticks(item.pop("start"), project, anchor)
            else:
                start_local = cursor

            has_dur = "duration_ticks" in item or "duration" in item
            has_end = "end_ticks" in item or "end" in item
            if "duration_ticks" in item and "duration" in item:
                raise ValueError("specify either 'duration' or 'duration_ticks' on a note, not both")
            if has_dur and has_end:
                raise ValueError("specify duration or end on a note, not both")
            if "duration_ticks" in item:
                duration_ticks = parse_duration_to_ticks(
                    item.pop("duration_ticks"), project, start_ticks=anchor + start_local
                )
            elif "duration" in item:
                duration_ticks = parse_duration_to_ticks(
                    item.pop("duration"), project, start_ticks=anchor + start_local
                )
            elif has_end:
                raw_end = item.pop("end_ticks") if "end_ticks" in item else item.pop("end")
                end_local = parse_clip_local_position_to_ticks(raw_end, project, anchor)
                duration_ticks = end_local - start_local
                if duration_ticks <= 0:
                    raise ValueError(f"note end ({raw_end!r}) must be greater than start ({start_local} ticks)")
            else:
                raise ValueError("note requires 'duration' (e.g. '1/4', '1/8.') or 'duration_ticks'")

            if "pitch" not in item:
                raise ValueError("note requires 'pitch' (e.g. 'C4', 'F#4', or MIDI integer 0..127)")
            item["pitch"] = parse_pitch_to_midi(item["pitch"])
            item["start_ticks"] = start_local
            item["duration_ticks"] = duration_ticks
            cursor = start_local + duration_ticks
            normalized.append(item)
        except ValueError as exc:
            raise ValueError(f"notes[{index}]: {exc}") from exc
    return normalized


def normalize_note_sequence(
    notes: list[dict[str, Any]],
    project: Project,
    *,
    default_start: int | float | str | None = None,
) -> list[dict[str, Any]]:
    """Expand a sequence of notes/rests with optional sequential cursor auto-advance."""
    if not isinstance(notes, list):
        raise ValueError("notes must be a list of note objects")
    cursor = (
        parse_position_to_ticks(default_start, project)
        if default_start is not None
        else 0
    )
    normalized: list[dict[str, Any]] = []
    for index, raw in enumerate(notes):
        try:
            note_payload, cursor = normalize_note_item(raw, project, cursor_ticks=cursor)
        except ValueError as exc:
            raise ValueError(f"notes[{index}]: {exc}") from exc
        if note_payload is not None:
            normalized.append(note_payload)
    return normalized


def describe_position(ticks: int, project: Project) -> dict[str, Any]:
    """Return full multi-unit representation of a timeline position."""
    sig = project.signature_at_tick(ticks)
    bar_1, beat_1, sub_1 = project.measure_position(ticks)
    return {
        "ticks": int(ticks),
        "bar_beat": format_ticks_bar_beat(ticks, project),
        "bar": bar_1,
        "beat": beat_1,
        "subdivision": sub_1,
        "seconds": round(float(project.ticks_to_seconds(ticks)), 6),
        "beats_from_start": round(float(ticks) / project.ppq, 6),
        "bpm": round(float(project.bpm_at(ticks)), 4),
        "time_signature": f"{sig.numerator}/{sig.denominator}",
    }


def project_ruler(
    project: Project,
    *,
    start_bar: int = 1,
    bar_count: int = 16,
) -> dict[str, Any]:
    """Return the project's musical ruler: PPQ, tempo map, signature map, and bar table."""
    if start_bar < 1:
        raise ValueError("start_bar must be >= 1 (1-based)")
    if bar_count < 1 or bar_count > 256:
        raise ValueError("bar_count must be between 1 and 256")

    tempo_points = [
        {
            "ticks": int(pt.ticks),
            "bar_beat": format_ticks_bar_beat(pt.ticks, project),
            "seconds": round(float(project.ticks_to_seconds(pt.ticks)), 6),
            "bpm": float(pt.bpm),
            "curve": pt.curve,
            **({"curve_mid_bpm": float(pt.curve_mid_bpm)} if pt.curve_mid_bpm is not None else {}),
        }
        for pt in project.normalized_tempo_map()
    ]
    sig_points = [
        {
            "bar": int(pt.bar) + 1,
            "bar_0based": int(pt.bar),
            "ticks": int(project.ticks_for_bar(pt.bar)),
            "seconds": round(float(project.ticks_to_seconds(project.ticks_for_bar(pt.bar))), 6),
            "time_signature": f"{pt.numerator}/{pt.denominator}",
            "numerator": int(pt.numerator),
            "denominator": int(pt.denominator),
        }
        for pt in project.normalized_signature_map()
    ]
    bars: list[dict[str, Any]] = []
    for bar_num in range(start_bar, start_bar + bar_count):
        bar_idx = bar_num - 1
        s_ticks = int(project.ticks_for_bar(bar_idx))
        e_ticks = int(project.ticks_for_bar(bar_idx + 1))
        sig = project.signature_at_bar(bar_idx)
        bars.append({
            "bar": bar_num,
            "time_signature": f"{sig.numerator}/{sig.denominator}",
            "start_ticks": s_ticks,
            "end_ticks": e_ticks,
            "duration_ticks": e_ticks - s_ticks,
            "start_s": round(float(project.ticks_to_seconds(s_ticks)), 6),
            "end_s": round(float(project.ticks_to_seconds(e_ticks)), 6),
            "bpm_at_start": round(float(project.bpm_at(s_ticks)), 4),
        })
    return {
        "project_id": project.id,
        "ppq": int(project.ppq),
        "bpm": float(project.bpm),
        "time_signature": f"{project.time_signature.numerator}/{project.time_signature.denominator}",
        "tempo_map": tempo_points,
        "signature_map": sig_points,
        "bars": bars,
    }


def convert_musical_units(
    project: Project | None = None,
    *,
    positions: list[int | float | str] | None = None,
    durations: list[int | float | str] | None = None,
    pitches: list[int | str] | None = None,
    chords: list[str] | None = None,
    reference_position: int | float | str = "1:1",
    include_ruler: bool = False,
    start_bar: int = 1,
    bar_count: int = 16,
    bpm: float = 120.0,
    time_signature: str = "4/4",
    ppq: int = 480,
) -> dict[str, Any]:
    """Batch-convert musical positions, durations, pitches, and chords with exact project math."""
    if project is None:
        num, den = parse_time_signature(time_signature)
        from bdf_studio.core.models import TimeSignature

        effective_project = Project(
            title="Unit Conversion Reference",
            ppq=int(ppq),
            bpm=float(bpm),
            time_signature=TimeSignature(numerator=num, denominator=den),
        )
    else:
        effective_project = project

    ref_ticks = parse_position_to_ticks(reference_position, effective_project)
    out: dict[str, Any] = {
        "ppq": int(effective_project.ppq),
        "bpm": float(effective_project.bpm),
        "time_signature": f"{effective_project.time_signature.numerator}/{effective_project.time_signature.denominator}",
    }
    if project is not None:
        out["project_id"] = project.id

    if positions:
        converted_pos = []
        for item in positions:
            ticks = parse_position_to_ticks(item, effective_project)
            converted_pos.append({"input": item, **describe_position(ticks, effective_project)})
        out["positions"] = converted_pos

    if durations:
        converted_dur = []
        for item in durations:
            d_ticks = parse_duration_to_ticks(item, effective_project, start_ticks=ref_ticks)
            d_secs = float(effective_project.tick_duration_seconds(ref_ticks, d_ticks))
            converted_dur.append({
                "input": item,
                "reference_bar_beat": format_ticks_bar_beat(ref_ticks, effective_project),
                "ticks": int(d_ticks),
                "beats": round(d_ticks / effective_project.ppq, 6),
                "musical": format_duration_musical(d_ticks, effective_project),
                "seconds": round(d_secs, 6),
                "ms": round(d_secs * 1000.0, 3),
            })
        out["durations"] = converted_dur

    if pitches:
        converted_pitches = []
        for item in pitches:
            midi = parse_pitch_to_midi(item)
            hz = 440.0 * (2.0 ** ((midi - 69.0) / 12.0))
            converted_pitches.append({
                "input": item,
                "midi": midi,
                "pitch_name": midi_to_pitch_name(midi),
                "pitch_name_flat": midi_to_pitch_name(midi, prefer_flats=True),
                "pitch_class": midi % 12,
                "hz": round(hz, 3),
            })
        out["pitches"] = converted_pitches

    if chords:
        converted_chords = []
        for item in chords:
            root_pc, quality, bass_pc = parse_chord_symbol(item)
            converted_chords.append({
                "input": item,
                "label": format_chord_symbol(root_pc, quality, bass_pc),
                "root": root_pc,
                "root_name": ROOT_NAMES[root_pc],
                "quality": quality,
                "bass_pc": bass_pc,
                "bass_name": ROOT_NAMES[bass_pc] if bass_pc is not None else None,
            })
        out["chords"] = converted_chords

    if include_ruler or not any([positions, durations, pitches, chords]):
        out["ruler"] = project_ruler(effective_project, start_bar=start_bar, bar_count=bar_count)
    return out


def build_project_summary(
    project: Project,
    *,
    max_notes_per_track: int = 16,
) -> dict[str, Any]:
    """Return a compact, human-readable project overview without dumping raw 50KB JSON."""
    dur_ticks = int(project.duration_ticks())
    dur_seconds = round(float(project.ticks_to_seconds(dur_ticks)), 3)
    tracks_out: list[dict[str, Any]] = []
    for idx, track in enumerate(project.tracks):
        notes_sorted = sorted(track.notes, key=lambda n: (n.start_ticks, n.pitch))
        sample_notes = [
            {
                "id": note.id,
                "bar_beat": format_ticks_bar_beat(note.start_ticks, project),
                "duration": format_duration_musical(note.duration_ticks, project),
                "pitch_name": midi_to_pitch_name(note.pitch),
                "midi": int(note.pitch),
                "lyric": note.lyric,
            }
            for note in notes_sorted[: max(0, int(max_notes_per_track))]
        ]
        clips_out = [
            {
                "id": clip.id,
                "label": clip.label,
                "bar_beat": format_ticks_bar_beat(clip.start_ticks, project),
                "start_s": round(float(project.ticks_to_seconds(clip.start_ticks)), 3),
                "duration_s": (
                    round(float(project.tick_duration_seconds(clip.start_ticks, clip.duration_ticks)), 3)
                    if clip.duration_ticks is not None
                    else None
                ),
            }
            for clip in (track.clips or [])[:8]
        ]
        midi_clips_out = [
            {
                "id": mc.id,
                "name": mc.name,
                "bar_beat": format_ticks_bar_beat(mc.start_ticks, project),
                "duration": format_duration_musical(mc.duration_ticks, project),
                "note_count": len(mc.notes or []),
            }
            for mc in (track.midi_clips or [])[:8]
        ]
        t_info: dict[str, Any] = {
            "index": idx,
            "id": track.id,
            "name": track.name,
            "type": track.type.value,
            "language": track.language,
            "mute": bool(track.mute),
            "solo": bool(track.solo),
            "volume": float(track.volume),
            "pan": float(track.pan),
            "output_target": track.output_target,
            "note_count": len(notes_sorted),
            "audio_clip_count": len(track.clips or []),
            "midi_clip_count": len(track.midi_clips or []),
            "breath_count": len(track.breaths or []),
            "effect_count": len(track.effects or []),
            "frozen": track.frozen is not None,
        }
        if track.type.value == "vocal":
            t_info["vocal_engine"] = track.vocal_engine
            if track.diffsinger_voicebank_id:
                t_info["diffsinger_voicebank_id"] = track.diffsinger_voicebank_id
            if track.voice_id:
                t_info["voice_id"] = track.voice_id
        if notes_sorted:
            t_info["note_span"] = {
                "start": format_ticks_bar_beat(notes_sorted[0].start_ticks, project),
                "end": format_ticks_bar_beat(
                    max(n.end_ticks for n in notes_sorted), project
                ),
                "pitch_range": [
                    midi_to_pitch_name(min(n.pitch for n in notes_sorted)),
                    midi_to_pitch_name(max(n.pitch for n in notes_sorted)),
                ],
            }
            t_info["notes_preview"] = sample_notes
            if len(notes_sorted) > len(sample_notes):
                t_info["notes_truncated"] = len(notes_sorted) - len(sample_notes)
        if clips_out:
            t_info["audio_clips_preview"] = clips_out
        if midi_clips_out:
            t_info["midi_clips_preview"] = midi_clips_out
        tracks_out.append(t_info)

    chord_clips_out = [
        {
            "id": clip.id,
            "bar_beat": format_ticks_bar_beat(clip.start_ticks, project),
            "chords": [chord_label(ch) for ch in (clip.chords or [])],
            "loop_count": int(clip.loop_count),
        }
        for clip in (project.chord_track.clips or [])[:8]
    ]
    buses_out = [
        {
            "id": bus.id,
            "name": bus.name,
            "volume": float(bus.volume),
            "pan": float(bus.pan),
            "output_target": bus.output_target,
            "effect_count": len(bus.effects or []),
        }
        for bus in (project.buses or [])
    ]
    return {
        "id": project.id,
        "title": project.title,
        "ppq": int(project.ppq),
        "bpm": float(project.bpm),
        "time_signature": f"{project.time_signature.numerator}/{project.time_signature.denominator}",
        "tempo_points": len(project.tempo_map or []),
        "signature_points": len(project.signature_map or []),
        "duration": {
            "ticks": dur_ticks,
            "end_bar_beat": format_ticks_bar_beat(dur_ticks, project),
            "seconds": dur_seconds,
        },
        "master_volume": float(project_master_volume(project)),
        "room_size": project.room_size,
        "tracks": tracks_out,
        "buses": buses_out,
        "chord_clips": chord_clips_out,
        "has_video": project.video_track.clip is not None,
    }


def _is_midi_clip_dict(payload: dict[str, Any], parent_key: str | None) -> bool:
    if not isinstance(payload.get("notes"), list):
        return False
    st = payload.get("start_ticks")
    if not isinstance(st, int) or isinstance(st, bool):
        return False
    return parent_key == "midi_clips" or "controller_curves" in payload or "duration_ticks" in payload


def _is_chord_clip_dict(payload: dict[str, Any]) -> bool:
    if not isinstance(payload.get("chords"), list):
        return False
    st = payload.get("start_ticks")
    return isinstance(st, int) and not isinstance(st, bool)


def _is_midi_note_pitch_dict(payload: dict[str, Any]) -> bool:
    if any(k in payload for k in ("mode", "script", "prompt", "speech_rows", "voice")):
        return False
    has_note_timing = (
        isinstance(payload.get("start_ticks"), int)
        and not isinstance(payload.get("start_ticks"), bool)
        and isinstance(payload.get("duration_ticks"), int)
        and not isinstance(payload.get("duration_ticks"), bool)
    )
    return has_note_timing or "velocity" in payload or "lyric" in payload


def annotate_human_units(
    payload: Any,
    project: Project | None,
    *,
    _depth: int = 0,
    clip_offset_ticks: int | None = None,
    is_clip_local: bool = False,
    _parent_key: str | None = None,
) -> Any:
    """Attach lightweight human-readable musical coordinates onto tool response payloads."""
    if project is None or _depth > 6:
        return payload
    if isinstance(payload, list):
        return [
            annotate_human_units(
                item,
                project,
                _depth=_depth + 1,
                clip_offset_ticks=clip_offset_ticks,
                is_clip_local=is_clip_local,
                _parent_key=_parent_key,
            )
            for item in payload
        ]
    if not isinstance(payload, dict):
        return payload

    is_midi_clip = _is_midi_clip_dict(payload, _parent_key)
    is_chord_clip = _is_chord_clip_dict(payload)
    parent_clip_start: int | None = (
        int(payload["start_ticks"]) if (is_midi_clip or is_chord_clip) else None
    )

    out: dict[str, Any] = {}
    for key, val in payload.items():
        if key in {"phonemes", "pitch_curve", "waveform_peaks"}:
            out[key] = val
        elif is_midi_clip and key == "notes" and isinstance(val, list):
            out[key] = annotate_human_units(
                val,
                project,
                _depth=_depth + 1,
                clip_offset_ticks=parent_clip_start,
                is_clip_local=True,
                _parent_key=key,
            )
        elif is_chord_clip and key == "chords" and isinstance(val, list):
            out[key] = annotate_human_units(
                val,
                project,
                _depth=_depth + 1,
                clip_offset_ticks=parent_clip_start,
                is_clip_local=True,
                _parent_key=key,
            )
        elif isinstance(val, (dict, list)):
            out[key] = annotate_human_units(
                val,
                project,
                _depth=_depth + 1,
                clip_offset_ticks=None,
                is_clip_local=False,
                _parent_key=key,
            )
        else:
            out[key] = val

    start_ticks = out.get("start_ticks")
    duration_ticks = out.get("duration_ticks")
    end_ticks = out.get("end_ticks")
    ticks_single = out.get("ticks")
    pitch = out.get("pitch")

    if isinstance(start_ticks, int) and not isinstance(start_ticks, bool) and start_ticks >= 0:
        if is_clip_local:
            if clip_offset_ticks is not None:
                abs_start = int(clip_offset_ticks) + start_ticks
                out.setdefault("bar_beat", format_ticks_bar_beat(abs_start, project))
                out.setdefault("start_s", round(float(project.ticks_to_seconds(abs_start)), 4))
                if isinstance(duration_ticks, int) and not isinstance(duration_ticks, bool) and duration_ticks > 0:
                    abs_end = abs_start + duration_ticks
                    out.setdefault("end_bar_beat", format_ticks_bar_beat(abs_end, project))
                    out.setdefault("duration_musical", format_duration_musical(duration_ticks, project))
                    out.setdefault("duration_s", round(float(project.tick_duration_seconds(abs_start, duration_ticks)), 4))
            elif isinstance(duration_ticks, int) and not isinstance(duration_ticks, bool) and duration_ticks > 0:
                out.setdefault("duration_musical", format_duration_musical(duration_ticks, project))
        else:
            out.setdefault("bar_beat", format_ticks_bar_beat(start_ticks, project))
            out.setdefault("start_s", round(float(project.ticks_to_seconds(start_ticks)), 4))
            if isinstance(duration_ticks, int) and not isinstance(duration_ticks, bool) and duration_ticks > 0:
                computed_end = start_ticks + duration_ticks
                out.setdefault("end_bar_beat", format_ticks_bar_beat(computed_end, project))
                out.setdefault("duration_musical", format_duration_musical(duration_ticks, project))
                out.setdefault("duration_s", round(float(project.tick_duration_seconds(start_ticks, duration_ticks)), 4))
    elif not is_clip_local and isinstance(ticks_single, int) and not isinstance(ticks_single, bool) and ticks_single >= 0:
        out.setdefault("bar_beat", format_ticks_bar_beat(ticks_single, project))
        out.setdefault("seconds", round(float(project.ticks_to_seconds(ticks_single)), 4))

    if not is_clip_local and isinstance(end_ticks, int) and not isinstance(end_ticks, bool) and end_ticks >= 0:
        out.setdefault("end_bar_beat", format_ticks_bar_beat(end_ticks, project))
        out.setdefault("end_s", round(float(project.ticks_to_seconds(end_ticks)), 4))

    if isinstance(pitch, int) and not isinstance(pitch, bool) and 0 <= pitch <= 127 and _is_midi_note_pitch_dict(out):
        out.setdefault("pitch_name", midi_to_pitch_name(pitch))

    if (
        isinstance(out.get("root"), int)
        and not isinstance(out.get("root"), bool)
        and isinstance(out.get("quality"), str)
        and out.get("quality") in CHORD_QUALITIES
    ):
        bass = out.get("bass_pc")
        out.setdefault(
            "chord_name",
            format_chord_symbol(
                out["root"],
                out["quality"],
                bass if isinstance(bass, int) and not isinstance(bass, bool) else None,
            ),
        )

    return out
