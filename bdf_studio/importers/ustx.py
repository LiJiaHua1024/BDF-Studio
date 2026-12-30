from __future__ import annotations

import math
import re
from pathlib import Path

import yaml

from bdf_studio.core.audio_editing import auto_analyze_clip_on_placement
from bdf_studio.core.models import (
    AudioClip,
    EnvelopePoint,
    Note,
    Phoneme,
    PitchPoint,
    Project,
    TempoPoint,
    TimeSignature,
    TimeSignaturePoint,
    Track,
    TrackType,
    Vibrato,
)
from bdf_studio.core.phonemes import (
    PhonemeError,
    build_timed_phonemes_from_symbols,
    is_latin_lyric_letter,
    phonemes_for_text,
    validate_phoneme_inventory,
    validate_phoneme_timing,
)
from bdf_studio.importers import trim_overlapping_monophonic_notes

_OPENUTAU_COLOR_HEX = {
    "Pink": "#F06292", "Red": "#EF5350", "Orange": "#FF8A65", "Yellow": "#FBC02D",
    "Light Green": "#CDDC39", "Green": "#66BB6A", "Light Blue": "#4FC3F7", "Blue": "#4EA6EA",
    "Purple": "#BA68C8", "Pink2": "#E91E63", "Red2": "#D32F2F", "Orange2": "#FF5722",
    "Yellow2": "#FF8F00", "Light Green2": "#AFB42B", "Green2": "#2E7D32",
    "Light Blue2": "#1976D2", "Blue2": "#3949AB", "Purple2": "#7B1FA2",
}


def _ustx_error(label: str) -> RuntimeError:
    return RuntimeError(f"invalid USTX project: {label}")


def _array(value: object, label: str) -> list:
    if value is None:
        return []
    if not isinstance(value, list):
        raise _ustx_error(f"{label} must be an array")
    return value


def _mapping(value: object, label: str) -> dict:
    if not isinstance(value, dict):
        raise _ustx_error(f"{label} must be an object")
    return value


def _integer(value: object, label: str) -> int:
    if isinstance(value, bool):
        raise _ustx_error(f"{label} must be numeric")
    try:
        return int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError, OverflowError) as exc:
        raise _ustx_error(f"{label} must be numeric") from exc


def _floating(value: object, label: str) -> float:
    if isinstance(value, bool):
        raise _ustx_error(f"{label} must be numeric")
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError, OverflowError) as exc:
        raise _ustx_error(f"{label} must be numeric") from exc
    if not math.isfinite(number):
        raise _ustx_error(f"{label} must be finite")
    return number


def _boolean(value: object, label: str, default: bool = False) -> bool:
    if value is None:
        return default
    if not isinstance(value, bool):
        raise _ustx_error(f"{label} must be boolean")
    return value


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def _linear_volume(db: float) -> float:
    """Convert OpenUtau's -24..+12 dB fader scale to BDF Studio linear gain."""
    return round(10.0 ** (_clamp(float(db), -24.0, 12.0) / 20.0), 6)


def _color_hex(name: object) -> str:
    return _OPENUTAU_COLOR_HEX.get(str(name or ""), "#4EA6EA")


_MAX_USTX_FILE_BYTES = 64 * 1024 * 1024


def _pitch_curve(
    raw_points,
    *,
    snap_first: bool = False,
    expected_snap_cents: float | None = None,
) -> list[PitchPoint]:
    raw_entries: list[tuple[float, float]] = []
    for point in _array(raw_points, "pitch data"):
        point = _mapping(point, "pitch point")
        raw_entries.append(
            (_floating(point.get("x", 0.0), "pitch x"), _floating(point.get("y", 0.0), "pitch y") * 10.0)
        )
    if snap_first and raw_entries and expected_snap_cents is not None:
        # Strip OpenUtau's generated default snap anchor BEFORE PitchPoint ±600c
        # validation so contiguous leaps wider than 6 semitones import cleanly.
        first_x, first_cents = raw_entries[0]
        is_default_snap = abs(first_x - (-40.0)) <= 1e-3
        is_shifted_snap = (
            len(raw_entries) >= 2
            and raw_entries[1][0] <= -40.0
            and abs(first_x - (raw_entries[1][0] - 1.0)) <= 1e-2
        )
        clamped_expected = _clamp(expected_snap_cents, -600.0, 600.0)
        if (is_default_snap or is_shifted_snap) and (
            abs(first_cents - expected_snap_cents) <= 1.0
            or abs(first_cents - clamped_expected) <= 1.0
        ):
            raw_entries.pop(0)
    points = [
        PitchPoint(offset_ms=offset_ms, cents=_clamp(cents, -600.0, 600.0))
        for offset_ms, cents in raw_entries
    ]
    # OpenUtau requires the two default points even for untouched notes. Do not
    # mistake those serializer defaults for intentional user-drawn pitch automation.
    if len(points) == 2 and points[0].offset_ms == -40 and points[0].cents == 0 and points[1].offset_ms == 40 and points[1].cents == 0:
        return []
    return points


def _vibrato(raw) -> Vibrato | None:
    if raw is None:
        return None
    raw = _mapping(raw, "vibrato")
    length = _floating(raw.get("length", 0.0), "vibrato length")
    if length <= 0.0:
        return None
    raw_period = _floating(raw.get("period", 175.0), "vibrato period")
    if raw_period <= 0.0:
        raise _ustx_error("vibrato period must be positive")
    period = _clamp(raw_period, 5.0, 500.0)
    return Vibrato(
        start_ratio=_clamp(1.0 - length / 100.0, 0.0, 1.0),
        depth_cents=_clamp(_floating(raw.get("depth", 25.0), "vibrato depth"), 5.0, 200.0),
        frequency_hz=1000.0 / period,
        phase=(_floating(raw.get("shift", 0.0), "vibrato shift") / 100.0) * 2.0 * math.pi,
        attack_ratio=_clamp(_floating(raw.get("in", 0.0), "vibrato attack") / 100.0, 0.0, 1.0),
        release_ratio=_clamp(_floating(raw.get("out", 0.0), "vibrato release") / 100.0, 0.0, 1.0),
    )


def _ticks_offset_to_ms(project: Project | None, start_ticks: int, offset_ticks: float) -> float:
    if abs(offset_ticks) <= 1e-9:
        return 0.0
    if project is None:
        return float(offset_ticks) * 60000.0 / (120.0 * 480.0)
    return project.seconds_between_ticks(start_ticks, start_ticks + offset_ticks) * 1000.0


def _rebase_phonemes_to_beat_anchor(raw_phonemes: list[Phoneme], note_ms: float) -> list[Phoneme]:
    """Rebase imported phoneme timings so the first vowel anchors at 0ms.

    Pre-vowel consonants are placed contiguously in the [-90ms, -40ms] preonset zone,
    and post-onset phonemes span ``note_ms`` contiguously with positive durations.
    Returns ``[]`` if ``raw_phonemes`` lacks a vowel or cannot satisfy beat-anchor rules.
    """
    if not raw_phonemes:
        return []
    first_vowel_idx = next((idx for idx, p in enumerate(raw_phonemes) if p.is_vowel), None)
    if first_vowel_idx is None or first_vowel_idx * 5.0 > 90.0:
        return []

    rebased: list[Phoneme] = []
    if first_vowel_idx > 0:
        pre = raw_phonemes[:first_vowel_idx]
        pre_durs = [max(5.0, float(p.duration_ms)) for p in pre]
        pre_total = sum(pre_durs)
        target_pre = min(90.0, max(40.0, pre_total))
        scale = target_pre / pre_total if pre_total > 0 else 1.0
        scaled_pre = [max(5.0, round(d * scale, 2)) for d in pre_durs]
        if sum(scaled_pre) > 90.0:
            excess = sum(scaled_pre) - 90.0
            slack = sum(max(0.0, d - 5.0) for d in scaled_pre)
            if slack + 1e-6 < excess:
                return []
            scaled_pre = [
                round(max(5.0, d - excess * (max(0.0, d - 5.0) / slack)), 2) if slack > 0 else 5.0
                for d in scaled_pre
            ]
        cursor = -round(sum(scaled_pre), 2)
        for idx, (p, dur) in enumerate(zip(pre, scaled_pre, strict=False)):
            start_ms = round(cursor, 2)
            duration_ms = round(max(5.0, -start_ms), 2) if idx == first_vowel_idx - 1 else dur
            rebased.append(
                Phoneme(
                    symbol=p.symbol,
                    start_ms=start_ms,
                    duration_ms=duration_ms,
                    is_vowel=False,
                    locked=bool(p.locked),
                )
            )
            cursor = round(start_ms + duration_ms, 2)

    post = raw_phonemes[first_vowel_idx:]
    post_durs = [max(5.0, float(p.duration_ms)) for p in post]
    post_total = sum(post_durs)
    target_post = max(20.0, float(note_ms), 5.0 * len(post))
    post_scale = target_post / post_total if post_total > 0 else 1.0
    cursor = 0.0
    for idx, (p, raw_d) in enumerate(zip(post, post_durs, strict=False)):
        start_ms = 0.0 if idx == 0 else round(cursor, 2)
        if idx == len(post) - 1:
            duration_ms = round(max(5.0, target_post - start_ms), 2)
        else:
            duration_ms = max(5.0, round(raw_d * post_scale, 2))
        rebased.append(
            Phoneme(
                symbol=p.symbol,
                start_ms=start_ms,
                duration_ms=duration_ms,
                is_vowel=bool(p.is_vowel),
                locked=bool(p.locked),
            )
        )
        cursor = round(start_ms + duration_ms, 2)

    try:
        validate_phoneme_inventory(rebased)
        validate_phoneme_timing(rebased, require_beat_anchor=True)
        if first_vowel_idx > 0 and not (35.0 <= abs(rebased[0].start_ms) <= 95.0):
            return []
    except (PhonemeError, ValueError):
        return []
    return rebased


def _build_beat_anchored_ustx_phonemes(
    symbols: list[str],
    note_ms: float,
    *,
    offsets_ms: list[float | None] | None = None,
    locked_flags: list[bool] | None = None,
) -> list[Phoneme]:
    raw_phonemes: list[Phoneme] = []
    try:
        raw_phonemes = build_timed_phonemes_from_symbols(
            symbols,
            note_ms,
            offsets_ms=offsets_ms,
            locked_flags=locked_flags,
        )
    except (PhonemeError, ValueError):
        try:
            raw_phonemes = build_timed_phonemes_from_symbols(
                symbols,
                note_ms,
                locked_flags=locked_flags,
            )
        except (PhonemeError, ValueError):
            return []
    rebased = _rebase_phonemes_to_beat_anchor(raw_phonemes, note_ms)
    if rebased:
        return rebased
    try:
        fallback = build_timed_phonemes_from_symbols(symbols, note_ms, locked_flags=locked_flags)
    except (PhonemeError, ValueError):
        return []
    return _rebase_phonemes_to_beat_anchor(fallback, note_ms)


def _infer_ustx_track_language(ordered_voice_parts: list[dict], openutau_phonemizer: str) -> str:
    all_lyrics_parts: list[str] = []
    override_prefixes: set[str] = set()
    for part in ordered_voice_parts:
        for raw_note in _array(part.get("notes"), "voice part notes"):
            note_map = _mapping(raw_note, "note")
            all_lyrics_parts.append(str(note_map.get("lyric", "") or ""))
            for item in _array(note_map.get("phoneme_overrides"), "phoneme overrides"):
                ov_map = _mapping(item, "phoneme override")
                sym = str(ov_map.get("phoneme", "") or "").strip()
                if "/" in sym:
                    override_prefixes.add(sym.split("/", 1)[0].strip().lower())
    all_lyrics = "".join(all_lyrics_parts)
    has_kana = any("\u3040" <= ch <= "\u30ff" for ch in all_lyrics)
    has_han = any("\u3400" <= ch <= "\u9fff" or "\uf900" <= ch <= "\ufaff" for ch in all_lyrics)
    has_latin = any(is_latin_lyric_letter(ch) for ch in all_lyrics)
    phonemizer_lower = str(openutau_phonemizer or "").strip().lower()

    if has_kana or "japanese" in phonemizer_lower or "ja" in override_prefixes:
        return "ja"
    if "cantonese" in phonemizer_lower or "yue" in override_prefixes:
        return "mixed-yue" if has_latin else "yue"
    if "chinese" in phonemizer_lower or "mandarin" in phonemizer_lower:
        return "mixed" if (has_han and has_latin) else "zh"
    if "english" in phonemizer_lower:
        return "mixed" if has_han else "en"
    if has_han and has_latin:
        return "mixed"
    if has_latin:
        return "en"
    return "zh"


def _import_note(
    raw,
    part_position: int,
    previous_note: Note | None = None,
    *,
    project: Project | None = None,
    language: str = "zh",
    flexible_timing: bool = False,
) -> Note:
    raw = _mapping(raw, "note")
    overrides = sorted(
        (_mapping(item, "phoneme override") for item in _array(raw.get("phoneme_overrides"), "phoneme overrides")),
        key=lambda item: _integer(item.get("index", 0), "phoneme override index"),
    )
    raw_pitch = raw.get("pitch")
    raw_pitch = {} if raw_pitch is None else _mapping(raw_pitch, "note pitch")
    snap_first = _boolean(raw_pitch.get("snap_first", True), "pitch snap_first", default=True)
    raw_position = _integer(raw.get("position", 0), "note position")
    start_ticks = max(0, part_position + raw_position)
    pitch = max(0, min(127, _integer(raw.get("tone", 60), "note tone")))
    contiguous = previous_note is not None and previous_note.end_ticks == start_ticks
    expected_snap_cents = float((previous_note.pitch - pitch) * 100) if contiguous else 0.0
    points = _pitch_curve(
        raw_pitch.get("data"),
        snap_first=snap_first,
        expected_snap_cents=expected_snap_cents,
    )
    if len(points) == 1 and points[0].offset_ms == 40 and points[0].cents == 0:
        points = []
    duration_ticks = max(1, _integer(raw.get("duration", 1), "note duration"))
    note = Note(
        start_ticks=start_ticks,
        duration_ticks=duration_ticks,
        pitch=pitch,
        lyric=str(raw.get("lyric", "") or ""),
        pitch_curve=points,
        pitch_snap_first=snap_first,
        vibrato=_vibrato(raw.get("vibrato")),
    )
    if overrides:
        indexed: dict[int, dict] = {}
        for item in overrides:
            idx = _integer(item.get("index", 0), "phoneme override index")
            if idx >= 0:
                indexed[idx] = item
        if indexed:
            max_idx = max(indexed.keys())
            is_dense_symbols = (
                len(indexed) == max_idx + 1
                and all(i in indexed and bool(str(indexed[i].get("phoneme", "") or "").strip()) for i in range(max_idx + 1))
            )
            symbols: list[str] = []
            offsets_ms: list[float | None] = []
            locked_flags: list[bool] = []
            if is_dense_symbols:
                for i in range(max_idx + 1):
                    item = indexed[i]
                    symbols.append(str(item.get("phoneme", "") or "").strip())
                    if "offset" in item and item.get("offset") is not None:
                        offsets_ms.append(_ticks_offset_to_ms(project, start_ticks, _floating(item.get("offset"), "phoneme offset")))
                        locked_flags.append(True)
                    else:
                        offsets_ms.append(None)
                        locked_flags.append(False)
            else:
                try:
                    base_tokens = phonemes_for_text(note.lyric, language or "zh") if note.lyric else []
                except PhonemeError:
                    base_tokens = []
                merged_symbols = [tok.symbol for tok in base_tokens]
                merged_offsets: list[float | None] = [None] * len(merged_symbols)
                merged_locked: list[bool] = [False] * len(merged_symbols)
                for i, item in sorted(indexed.items()):
                    sym = str(item.get("phoneme", "") or "").strip()
                    has_offset = "offset" in item and item.get("offset") is not None
                    off_ms = _ticks_offset_to_ms(project, start_ticks, _floating(item.get("offset"), "phoneme offset")) if has_offset else None
                    if i < len(merged_symbols):
                        if sym:
                            merged_symbols[i] = sym
                        if has_offset:
                            merged_offsets[i] = off_ms
                            merged_locked[i] = True
                    elif sym:
                        merged_symbols.append(sym)
                        merged_offsets.append(off_ms)
                        merged_locked.append(has_offset)
                symbols, offsets_ms, locked_flags = merged_symbols, merged_offsets, merged_locked
            if symbols:
                note_ms = (
                    project.tick_duration_seconds(start_ticks, duration_ticks) * 1000.0
                    if project is not None
                    else duration_ticks * 60000.0 / (120.0 * 480.0)
                )
                if flexible_timing:
                    try:
                        built_flex = build_timed_phonemes_from_symbols(
                            symbols,
                            note_ms,
                            offsets_ms=offsets_ms,
                            locked_flags=locked_flags,
                        )
                        note.phonemes = built_flex if any(p.is_vowel for p in built_flex) else []
                    except (PhonemeError, ValueError):
                        note.phonemes = _build_beat_anchored_ustx_phonemes(
                            symbols,
                            note_ms,
                            offsets_ms=offsets_ms,
                            locked_flags=locked_flags,
                        )
                else:
                    note.phonemes = _build_beat_anchored_ustx_phonemes(
                        symbols,
                        note_ms,
                        offsets_ms=offsets_ms,
                        locked_flags=locked_flags,
                    )
    return note


def _import_curves(raw_curves, part_position: int) -> dict[str, list[EnvelopePoint]]:
    dynamic: list[EnvelopePoint] = []
    pitch: list[EnvelopePoint] = []
    air: list[EnvelopePoint] = []
    tension: list[EnvelopePoint] = []
    energy: list[EnvelopePoint] = []
    falsetto: list[EnvelopePoint] = []
    gender: list[EnvelopePoint] = []
    for curve in _array(raw_curves, "curves"):
        curve = _mapping(curve, "curve")
        abbr = str(curve.get("abbr") or "").strip().lower()
        xs = _array(curve.get("xs"), "curve xs")
        ys = _array(curve.get("ys"), "curve ys")
        if len(xs) != len(ys):
            raise _ustx_error("curve xs and ys length mismatch")
        for x, y in zip(xs, ys, strict=True):
            ticks = max(0, part_position + _integer(x, "curve x"))
            val_y = _floating(y, "curve y")
            if abbr == "dyn":
                dynamic.append(EnvelopePoint(ticks=ticks, value=_clamp(0.5 + val_y / 120.0, 0.0, 1.0)))
            elif abbr == "pitd":
                pitch.append(EnvelopePoint(ticks=ticks, value=_clamp(val_y, -600.0, 600.0)))
            elif abbr in {"brec", "bre"}:
                air.append(EnvelopePoint(ticks=ticks, value=_clamp(0.5 + val_y / 200.0, 0.0, 1.0)))
            elif abbr in {"tenc", "ten"}:
                tension.append(EnvelopePoint(ticks=ticks, value=_clamp(0.5 + val_y / 200.0, 0.0, 1.0)))
            elif abbr == "ene":
                energy.append(EnvelopePoint(ticks=ticks, value=_clamp(0.5 + val_y / 200.0, 0.0, 1.0)))
            elif abbr == "voic":
                voic = _clamp(val_y, 0.0, 100.0)
                falsetto.append(EnvelopePoint(ticks=ticks, value=_clamp(0.5 + (100.0 - voic) / 200.0, 0.0, 1.0)))
            elif abbr in {"genc", "gen"}:
                gender.append(EnvelopePoint(ticks=ticks, value=_clamp(0.5 + val_y / 200.0, 0.0, 1.0)))
    return {
        "dynamic": dynamic,
        "pitch_cents": pitch,
        "air": air,
        "tension": tension,
        "energy": energy,
        "falsetto": falsetto,
        "gender": gender,
    }


def _resolve_wave_path(
    ustx_path: Path,
    relative_path: object,
    *,
    allowed_root: Path | None = None,
    allow_external: bool = True,
) -> str:
    value = str(relative_path or "").replace("\\", "/")
    if not value:
        return ""
    raw_path = Path(value)
    is_abs_or_drive = raw_path.is_absolute() or value.startswith(("/", "\\")) or bool(re.match(r"^[A-Za-z]:", value))
    if is_abs_or_drive:
        if not allow_external:
            raise RuntimeError(f"USTX wave part path must be relative, not absolute: {value}")
        source = raw_path.resolve()
    else:
        if not allow_external and ".." in raw_path.parts:
            raise RuntimeError(f"USTX wave part path cannot traverse outside project directory: {value}")
        source = (ustx_path.parent / raw_path).resolve()
    if allowed_root is not None:
        root_resolved = allowed_root.resolve()
        if not source.is_relative_to(root_resolved):
            raise RuntimeError(f"USTX wave part path escapes allowed package root: {value}")
    elif not allow_external:
        base_resolved = ustx_path.parent.resolve()
        if not source.is_relative_to(base_resolved):
            raise RuntimeError(f"USTX wave part path escapes project directory: {value}")
    return str(source)


def import_ustx(
    path: Path,
    title: str | None = None,
    *,
    default_title: str | None = None,
    allowed_wave_root: Path | None = None,
    allow_external_waves: bool = True,
) -> Project:
    """Import a real OpenUtau 0.10 USTX project into BDF Studio timeline semantics."""
    path = Path(path)
    try:
        if path.stat().st_size > _MAX_USTX_FILE_BYTES:
            raise RuntimeError(f"invalid USTX project: file exceeds {_MAX_USTX_FILE_BYTES // (1024 * 1024)} MiB limit")
    except OSError as exc:
        raise RuntimeError(f"invalid USTX project: {exc}") from exc
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8").lstrip("\ufeff"))
    except (UnicodeDecodeError, yaml.YAMLError) as exc:
        raise RuntimeError(f"invalid USTX project: {exc}") from exc
    if not isinstance(raw, dict) or "tracks" not in raw:
        raise RuntimeError("invalid USTX project: missing tracks")
    if "ustx_version" in raw and raw["ustx_version"] is not None:
        raw_ver = raw["ustx_version"]
        if isinstance(raw_ver, bool):
            raise _ustx_error(f"unsupported ustx_version: {raw_ver!r}")
        ver_str = str(raw_ver).strip()
        ver_match = re.fullmatch(r"(\d+)(?:\.(\d+))?(?:\.(\d+))?", ver_str)
        if not ver_match or int(ver_match.group(1)) >= 2:
            raise _ustx_error(f"unsupported ustx_version: {raw_ver!r}")
    project = Project(title=title or str(raw.get("name") or default_title or path.stem), ppq=480)
    tempos = _array(raw.get("tempos"), "tempos")
    if tempos:
        tempos_by_tick: dict[int, float] = {}
        for item in tempos:
            item = _mapping(item, "tempo")
            ticks = _integer(item.get("position", 0), "tempo position")
            bpm = _floating(item.get("bpm", 120.0), "tempo bpm")
            if ticks < 0 or bpm <= 0.0:
                raise _ustx_error("tempo position or BPM out of supported range")
            tempos_by_tick[ticks] = _clamp(bpm, 1.0, 360.0)
        if tempos_by_tick:
            ordered_tempos = sorted(tempos_by_tick.items())
            if ordered_tempos[0][0] != 0:
                if raw.get("bpm") is not None:
                    fallback_bpm = _floating(raw.get("bpm"), "bpm")
                    if fallback_bpm <= 0.0:
                        raise _ustx_error("bpm out of supported range")
                    fallback_bpm = _clamp(fallback_bpm, 1.0, 360.0)
                else:
                    fallback_bpm = 120.0
                ordered_tempos.insert(0, (0, fallback_bpm))
            project.tempo_map = [TempoPoint(ticks=tick, bpm=bpm, curve="step") for tick, bpm in ordered_tempos]
            project.bpm = project.tempo_map[0].bpm
    elif raw.get("bpm") is not None:
        legacy_bpm = _floating(raw.get("bpm"), "bpm")
        if legacy_bpm <= 0.0:
            raise _ustx_error("bpm out of supported range")
        legacy_bpm = _clamp(legacy_bpm, 1.0, 360.0)
        project.bpm = legacy_bpm
        project.tempo_map = [TempoPoint(ticks=0, bpm=legacy_bpm, curve="step")]
    signatures = _array(raw.get("time_signatures"), "time signatures")
    if signatures:
        sigs_by_bar: dict[int, tuple[int, int]] = {}
        for item in signatures:
            item = _mapping(item, "time signature")
            bar = _integer(item.get("bar_position", 0), "time signature bar")
            num = _integer(item.get("beat_per_bar", 4), "time signature beats")
            den = _integer(item.get("beat_unit", 4), "time signature unit")
            if bar < 0 or not 1 <= num <= 32 or den not in {1, 2, 4, 8, 16, 32}:
                raise _ustx_error("time signature values out of supported range")
            sigs_by_bar[bar] = (num, den)
        if 0 in sigs_by_bar:
            num0, den0 = sigs_by_bar[0]
            project.time_signature = TimeSignature(numerator=num0, denominator=den0)
        project.signature_map = [
            TimeSignaturePoint(bar=bar, numerator=value[0], denominator=value[1])
            for bar, value in sorted(sigs_by_bar.items())
            if bar > 0
        ]

    voice_parts_by_track: dict[int, list[dict]] = {}
    for part in _array(raw.get("voice_parts"), "voice parts"):
        part = _mapping(part, "voice part")
        voice_parts_by_track.setdefault(_integer(part.get("track_no", 0), "voice part track"), []).append(part)
    wave_parts_by_track: dict[int, list[dict]] = {}
    for part in _array(raw.get("wave_parts"), "wave parts"):
        part = _mapping(part, "wave part")
        wave_parts_by_track.setdefault(_integer(part.get("track_no", 0), "wave part track"), []).append(part)

    for index, raw_track in enumerate(_array(raw.get("tracks"), "tracks")):
        raw_track = _mapping(raw_track, "track")
        voice_parts = voice_parts_by_track.get(index, [])
        track = Track(
            name=str(raw_track.get("track_name") or f"Track {index + 1}"),
            type=TrackType.VOCAL if voice_parts else TrackType.AUDIO,
            color=_color_hex(raw_track.get("track_color")),
            voice_id="zero-shot-reference",
            openutau_singer=str(raw_track.get("singer") or ""),
            openutau_phonemizer=str(raw_track.get("phonemizer") or ""),
            mute=_boolean(raw_track.get("mute", False), "track mute"),
            solo=_boolean(raw_track.get("solo", False), "track solo"),
            volume=_linear_volume(_floating(raw_track.get("volume", 0.0), "track volume")),
            pan=_clamp(_floating(raw_track.get("pan", 0.0), "track pan") / 100.0, -1.0, 1.0),
        )
        ordered_voice_parts = sorted(voice_parts, key=lambda item: _integer(item.get("position", 0), "voice part position"))
        comment_had_lang = False
        for part in ordered_voice_parts:
            comment = str(part.get("comment") or "")
            if comment.startswith("BDF Studio voice_id:"):
                raw_meta = comment.split(":", 1)[1].strip()
                segments = [seg.strip() for seg in raw_meta.split("|")]
                track.voice_id = segments[0] or "zero-shot-reference"
                for seg in segments[1:]:
                    if seg.startswith("lang="):
                        parsed_lang = seg[5:].strip().lower()
                        if parsed_lang in {"zh", "en", "ja", "yue", "mixed", "mixed-yue"}:
                            track.language = parsed_lang
                            comment_had_lang = True
                    elif seg.startswith("engine="):
                        parsed_engine = seg[7:].strip().lower()
                        if parsed_engine in {"auto", "soulx", "diffsinger"}:
                            track.vocal_engine = parsed_engine
        if not comment_had_lang and ordered_voice_parts:
            track.language = _infer_ustx_track_language(ordered_voice_parts, track.openutau_phonemizer)
        for part in ordered_voice_parts:
            position = _integer(part.get("position", 0), "voice part position")
            if position < 0:
                raise _ustx_error("voice part position cannot be negative")
            for raw_note in sorted(_array(part.get("notes"), "voice part notes"), key=lambda item: _integer(_mapping(item, "note").get("position", 0), "note position")):
                track.notes.append(
                    _import_note(
                        raw_note,
                        position,
                        track.notes[-1] if track.notes else None,
                        project=project,
                        language=track.language,
                        flexible_timing=(comment_had_lang and track.vocal_engine == "diffsinger"),
                    )
                )
            curves = _import_curves(part.get("curves"), position)
            track.automation.dynamic.extend(curves["dynamic"])
            track.automation.pitch_cents.extend(curves["pitch_cents"])
            track.automation.air.extend(curves["air"])
            track.automation.tension.extend(curves["tension"])
            track.automation.energy.extend(curves["energy"])
            track.automation.falsetto.extend(curves["falsetto"])
            track.automation.gender.extend(curves["gender"])
        pre_trim_durations = {note.id: note.duration_ticks for note in track.notes if note.phonemes}
        track.notes = trim_overlapping_monophonic_notes(track.notes)
        for note in track.notes:
            if note.phonemes and pre_trim_durations.get(note.id) != note.duration_ticks:
                trimmed_ms = project.tick_duration_seconds(note.start_ticks, note.duration_ticks) * 1000.0
                note.phonemes = _rebase_phonemes_to_beat_anchor(note.phonemes, trimmed_ms)
        track.automation.dynamic.sort(key=lambda point: point.ticks)
        track.automation.pitch_cents.sort(key=lambda point: point.ticks)
        track.automation.air.sort(key=lambda point: point.ticks)
        track.automation.tension.sort(key=lambda point: point.ticks)
        track.automation.energy.sort(key=lambda point: point.ticks)
        track.automation.falsetto.sort(key=lambda point: point.ticks)
        track.automation.gender.sort(key=lambda point: point.ticks)

        for part in sorted(wave_parts_by_track.get(index, []), key=lambda item: _integer(item.get("position", 0), "wave part position")):
            file_seconds = _floating(part.get("file_duration_ms", 0.0), "wave duration") / 1000.0
            skip = max(0, _integer(part.get("skip", 0), "wave skip"))
            trim = max(0, _integer(part.get("trim", 0), "wave trim"))
            position = max(0, _integer(part.get("position", 0), "wave position"))
            file_start_ticks = position - skip
            file_start_seconds = project.ticks_to_seconds(file_start_ticks)
            file_end_ticks = project.seconds_to_ticks_float(file_start_seconds + file_seconds)
            full_ticks = int(round(file_end_ticks - file_start_ticks))
            duration = max(1, full_ticks - skip - trim)
            source = _resolve_wave_path(
                path,
                part.get("relative_path"),
                allowed_root=allowed_wave_root,
                allow_external=allow_external_waves,
            )
            if not source:
                raise RuntimeError(f"USTX wave part {part.get('name') or '<unnamed>'} has no audio source path")
            imported_clip = AudioClip(
                path=source,
                start_ticks=position,
                duration_ticks=duration,
                offset_ticks=skip,
                fade_in_ticks=max(0, _integer(part.get("fadein", 0), "wave fade-in")),
                fade_out_ticks=max(0, _integer(part.get("fadeout", 0), "wave fade-out")),
                label=str(part.get("name") or Path(source).name),
            )
            auto_analyze_clip_on_placement(project, imported_clip)
            track.clips.append(imported_clip)
        project.add_track(track)
    return project
