from __future__ import annotations

import json
import math
from pathlib import Path

from bdf_studio.core.models import (
    EnvelopePoint,
    Note,
    Phoneme,
    Project,
    TempoPoint,
    TimeSignature,
    TimeSignaturePoint,
    Track,
)
from bdf_studio.core.phonemes import (
    JA_MORA_PHONEMES,
    PhonemeError,
    japanese_tokens,
    timed_phonemes,
    tokens_from_symbols,
)

_JAPANESE_SYMBOLS = frozenset(symbol for symbols in JA_MORA_PHONEMES.values() for symbol in symbols)


def _language_for_lyrics(text: str) -> str:
    if any("\u3040" <= char <= "\u30ff" for char in text):
        return "ja"
    has_cjk = any("\u3400" <= char <= "\u9fff" or "\uf900" <= char <= "\ufaff" for char in text)
    has_latin = any(("A" <= char <= "Z") or ("a" <= char <= "z") for char in text)
    if has_cjk and has_latin:
        return "mixed"
    if has_cjk:
        return "zh"
    if has_latin:
        return "en"
    return "zh"


def _monophonic_notes(notes: list[Note]) -> list[Note]:
    notes = sorted(notes, key=lambda note: (note.start_ticks, note.pitch))
    result: list[Note] = []
    for index, note in enumerate(notes):
        if index + 1 < len(notes):
            following = notes[index + 1]
            if note.end_ticks > following.start_ticks:
                trimmed = following.start_ticks - note.start_ticks
                if trimmed <= 0:
                    continue
                note.duration_ticks = trimmed
        result.append(note)
    return result


def _lyric_replaces_phonemes(lyric: str, symbols: list[str]) -> bool:
    """True when a Japanese note carries another editor's phoneme set and its lyric says the same thing."""
    if all(symbol.removeprefix("ja_").removeprefix("ja/") in _JAPANESE_SYMBOLS for symbol in symbols):
        return False
    if lyric.strip() in {"-", "+"}:
        return True
    try:
        japanese_tokens(lyric)
    except PhonemeError:
        return False
    return True


def _array_field(owner: dict, key: str, label: str) -> list:
    value = owner.get(key)
    if value is None:
        return []
    if not isinstance(value, list):
        raise RuntimeError(f"invalid Ufdata {label}: expected array")
    return value


def _integer(value: object, label: str) -> int:
    if isinstance(value, bool):
        raise RuntimeError(f"invalid Ufdata {label}: boolean not allowed")
    try:
        return int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError, OverflowError) as exc:
        raise RuntimeError(f"invalid Ufdata {label}") from exc


def _floating(value: object, label: str) -> float:
    if isinstance(value, bool):
        raise RuntimeError(f"invalid Ufdata {label}: boolean not allowed")
    try:
        out = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError, OverflowError) as exc:
        raise RuntimeError(f"invalid Ufdata {label}") from exc
    if not math.isfinite(out):
        raise RuntimeError(f"invalid Ufdata {label}: non-finite")
    return out


def _pitch_points(raw_pitch) -> list[EnvelopePoint]:
    if raw_pitch is None or raw_pitch == {}:
        return []
    if not isinstance(raw_pitch, dict):
        raise RuntimeError("invalid Ufdata pitch object")
    ticks = raw_pitch.get("ticks")
    values = raw_pitch.get("values")
    ticks = [] if ticks is None else ticks
    values = [] if values is None else values
    if not isinstance(ticks, list) or not isinstance(values, list):
        raise RuntimeError("invalid Ufdata pitch: ticks/values must be arrays")
    if len(ticks) != len(values):
        raise RuntimeError("invalid Ufdata pitch: ticks/values length mismatch")
    raw_abs = raw_pitch.get("isAbsolute", False)
    if raw_abs is not None and not isinstance(raw_abs, bool):
        raise RuntimeError("invalid Ufdata pitch: isAbsolute must be boolean")
    absolute = bool(raw_abs)
    points: list[EnvelopePoint] = []
    for tick, value in zip(ticks, values, strict=False):
        tick = _integer(tick, "pitch tick")
        if tick < 0:
            raise RuntimeError("invalid Ufdata pitch: negative tick")
        if value is None:
            if not absolute:
                raise RuntimeError("invalid Ufdata pitch: null values are only valid for absolute pitch")
            points.append(EnvelopePoint(ticks=tick, value=0.0, curve="step"))
        elif absolute:
            pitch = _floating(value, "absolute pitch")
            if not 0 <= pitch <= 127:
                raise RuntimeError("invalid Ufdata pitch: absolute pitch outside MIDI range")
            points.append(EnvelopePoint(ticks=tick, value=0.0, curve="step", absolute_pitch=pitch))
        else:
            cents = _floating(value, "relative pitch") * 100.0
            if abs(cents) > 600:
                raise RuntimeError("invalid Ufdata pitch: relative pitch exceeds BDF Studio ±600-cent automation range")
            points.append(EnvelopePoint(ticks=tick, value=round(cents, 6), curve="step"))
    return sorted(points, key=lambda point: point.ticks)


MAX_UFDATA_FILE_BYTES = 64 * 1024 * 1024


def import_ufdata(path: Path, title: str | None = None, *, default_title: str | None = None) -> Project:
    """Import a UtaFormatix `.ufdata` JSON project at 480 ticks/beat."""
    path = Path(path)
    if path.stat().st_size > MAX_UFDATA_FILE_BYTES:
        raise ValueError("Ufdata project file exceeds maximum supported size")
    try:
        raw = json.loads(path.read_text(encoding="utf-8").lstrip("\ufeff"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"invalid Ufdata JSON: {exc}") from exc
    format_version = _integer(raw.get("formatVersion", 0), "formatVersion") if isinstance(raw, dict) else 0
    if not isinstance(raw, dict) or format_version != 1:
        raise RuntimeError("unsupported Ufdata document: expected formatVersion 1")
    raw_project = raw.get("project")
    if not isinstance(raw_project, dict):
        raise RuntimeError("invalid Ufdata document: missing project object")
    project = Project(title=title or str(raw_project.get("name") or default_title or path.stem), ppq=480)
    measure_prefix = _integer(raw_project.get("measurePrefix", 0) or 0, "measurePrefix")
    if measure_prefix < 0:
        raise RuntimeError("invalid Ufdata measurePrefix")
    project.metadata["ufdata_import"] = {
        "measurePrefix": measure_prefix,
        "language_policy": "deterministic lyric-script inference (kana=ja, Latin=en, CJK=zh, Latin+CJK=mixed)",
        "overlap_policy": "overlapping imported notes are trimmed to a monophonic line and keep their lyrics",
        "phoneme_timing_policy": "untimed Ufdata phoneme symbols are re-timed with BDF Studio beat-anchored manual-override rules",
    }

    tempos: dict[int, float] = {}
    for item in _array_field(raw_project, "tempos", "tempos"):
        if not isinstance(item, dict):
            raise RuntimeError("invalid Ufdata tempo event")
        tick = _integer(item.get("tickPosition", 0), "tempo event")
        bpm = _floating(item.get("bpm", 0), "tempo event")
        if tick < 0 or not 1 <= bpm <= 360:
            raise RuntimeError("invalid Ufdata tempo event")
        tempos[tick] = round(bpm, 6)
    if tempos:
        ordered = sorted(tempos.items())
        if ordered[0][0] != 0:
            ordered.insert(0, (0, 120.0))
        project.tempo_map = [TempoPoint(ticks=tick, bpm=bpm, curve="step") for tick, bpm in ordered]
        project.bpm = project.tempo_map[0].bpm

    signatures: dict[int, tuple[int, int]] = {}
    for item in _array_field(raw_project, "timeSignatures", "timeSignatures"):
        if not isinstance(item, dict):
            raise RuntimeError("invalid Ufdata time signature")
        bar = _integer(item.get("measurePosition", 0), "time signature")
        numerator = _integer(item.get("numerator", 0), "time signature")
        denominator = _integer(item.get("denominator", 0), "time signature")
        if bar < 0 or not 1 <= numerator <= 32 or denominator not in {1, 2, 4, 8, 16, 32}:
            raise RuntimeError("invalid Ufdata time signature")
        signatures[bar] = (numerator, denominator)
    if signatures:
        base_sig = signatures.get(0, (4, 4))
        project.time_signature = TimeSignature(numerator=base_sig[0], denominator=base_sig[1])
        project.signature_map = [
            TimeSignaturePoint(bar=bar, numerator=value[0], denominator=value[1])
            for bar, value in sorted(signatures.items())
            if bar > 0
        ]

    for index, raw_track in enumerate(_array_field(raw_project, "tracks", "tracks")):
        if not isinstance(raw_track, dict):
            raise RuntimeError("invalid Ufdata track object")
        notes: list[Note] = []
        for raw_note in _array_field(raw_track, "notes", "track notes"):
            if not isinstance(raw_note, dict):
                raise RuntimeError("invalid Ufdata note object")
            start = _integer(raw_note.get("tickOn", -1), "note timing")
            end = _integer(raw_note.get("tickOff", -1), "note timing")
            pitch = _integer(raw_note.get("key", -1), "note pitch")
            if start < 0 or end <= start or not 0 <= pitch <= 127:
                raise RuntimeError("invalid Ufdata note timing or pitch")
            phoneme_text = str(raw_note.get("phoneme") or "")
            note = Note(
                start_ticks=start,
                duration_ticks=end - start,
                pitch=pitch,
                lyric=str(raw_note.get("lyric") or ""),
                phonemes=[Phoneme(symbol=part) for part in phoneme_text.split() if part],
            )
            notes.append(note)
        track = Track(name=str(raw_track.get("name") or f"Track {index + 1}"), notes=_monophonic_notes(notes))
        track.language = _language_for_lyrics("".join(note.lyric for note in track.notes))
        # Ufdata stores one untimed phoneme string per note. Re-time the explicit
        # symbols through the same beat-anchored manual-override rules used by the
        # editor; unknown/non-vowel inventories fail closed instead of rendering as
        # a substituted lyric.
        for note in track.notes:
            symbols = [phoneme.symbol for phoneme in note.phonemes]
            if not symbols:
                continue
            if track.language == "ja" and _lyric_replaces_phonemes(note.lyric, symbols):
                note.phonemes = []  # e.g. Vocaloid X-SAMPA; the kana lyric gives the reading at render time
                summary = project.metadata["ufdata_import"]
                summary["phoneme_notes_rederived"] = summary.get("phoneme_notes_rederived", 0) + 1
                continue
            duration_ms = project.tick_duration_seconds(note.start_ticks, note.duration_ticks) * 1000.0
            try:
                note.phonemes = timed_phonemes(tokens_from_symbols(symbols), duration_ms)
            except PhonemeError as exc:
                raise RuntimeError(f"unsupported Ufdata phoneme inventory on {track.name}: {exc}") from exc
        track.automation.pitch_cents.extend(_pitch_points(raw_track.get("pitch")))
        project.add_track(track)
    if not project.tracks:
        project.add_track(Track(name="Vocal 1"))
    return project
