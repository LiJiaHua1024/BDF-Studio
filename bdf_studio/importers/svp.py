"""Synthesizer V Studio (.svp) JSON importer for BDF Studio."""
from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

from bdf_studio.core.models import (
    EnvelopePoint,
    Note,
    Phoneme,
    Project,
    TempoPoint,
    TimeSignature,
    TimeSignaturePoint,
    Track,
    TrackType,
    Vibrato,
)
from bdf_studio.core.phonemes import (
    _ORDERED_REST_LYRICS,
    PhonemeError,
    _is_vowel,
    build_timed_phonemes_from_symbols,
    is_latin_lyric_letter,
    validate_phoneme_timing,
)
from bdf_studio.exporters.svp import UNITS_PER_TICK_AT_PPQ480
from bdf_studio.importers import trim_overlapping_monophonic_notes


def _svp_error(label: str) -> RuntimeError:
    return RuntimeError(f"invalid SVP project: {label}")


def _mapping(value: Any, label: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise _svp_error(f"{label} must be an object")
    return value


def _array(value: Any, label: str) -> list[Any]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise _svp_error(f"{label} must be an array")
    return value


def _float(value: Any, label: str) -> float:
    if isinstance(value, bool):
        raise ValueError(f"invalid SVP project: {label} must be numeric")
    try:
        out = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"invalid SVP project: {label} must be numeric") from exc
    if not math.isfinite(out):
        raise ValueError(f"invalid SVP project: {label} must be finite")
    return out


def _int(value: Any, label: str) -> int:
    if isinstance(value, bool):
        raise ValueError(f"invalid SVP project: {label} must be an integer")
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"invalid SVP project: {label} must be an integer") from exc


def _bool(value: Any, label: str, default: bool = False) -> bool:
    if value is None:
        return default
    if not isinstance(value, bool):
        raise ValueError(f"invalid SVP project: {label} must be boolean")
    return value


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def _ticks_from_blicks(blicks: float) -> int:
    value = float(blicks) / float(UNITS_PER_TICK_AT_PPQ480)
    if not math.isfinite(value) or abs(value) > 100_000_000:
        raise ValueError("invalid SVP project: blicks value is out of range or non-finite")
    return int(round(value))


def _hex_color(raw: Any) -> str:
    s = str(raw or "").strip().lstrip("#")
    if len(s) == 6 and all(ch in "0123456789abcdefABCDEF" for ch in s):
        return f"#{s.lower()}"
    return "#7c5cff"


def _parse_svp_curve(raw_curve: Any, mapper, *, offset_ticks: int = 0) -> list[EnvelopePoint]:
    if not isinstance(raw_curve, dict):
        return []
    raw_points = _array(raw_curve.get("points"), "curve points")
    if len(raw_points) % 2 != 0:
        raise ValueError("invalid SVP project: curve points array must have even length")
    out: list[EnvelopePoint] = []
    for idx in range(0, len(raw_points), 2):
        raw_ticks = offset_ticks + _ticks_from_blicks(_float(raw_points[idx], "curve point blick"))
        if raw_ticks < 0:
            raise ValueError("invalid SVP project: curve point blick cannot be negative")
        val = _float(raw_points[idx + 1], "curve point value")
        out.append(EnvelopePoint(ticks=raw_ticks, value=float(mapper(val))))
    out.sort(key=lambda p: p.ticks)
    return out


_SVP_LANG_ALIAS = {
    "japanese": "ja",
    "ja": "ja",
    "jp": "ja",
    "jpn": "ja",
    "mandarin": "zh",
    "chinese": "zh",
    "zh": "zh",
    "zh-cn": "zh",
    "cmn": "zh",
    "english": "en",
    "en": "en",
    "eng": "en",
    "cantonese": "yue",
    "yue": "yue",
    "zh-hk": "yue",
}
_SVP_PHONESET_LANG = {
    "romaji": "ja",
    "arpabet": "en",
    "jyutping": "yue",
}
_VALID_TRACK_LANGUAGES = {"zh", "en", "ja", "yue", "mixed", "mixed-yue"}
_JA_ONLY_PHONEMES = {"cl", "N", "ky", "gy", "sy", "zy", "ty", "dy", "ny", "hy", "by", "py", "my", "ry"}


def _parse_svp_explicit_language(main_ref: dict[str, Any]) -> str | None:
    """Extract explicit track/BDF language overrides (excluding voicebank catalog defaults)."""
    db = main_ref.get("database") if isinstance(main_ref.get("database"), dict) else {}
    voice = main_ref.get("voice") if isinstance(main_ref.get("voice"), dict) else {}
    bdf_lang = str(db.get("bdfLanguage") or "").strip().lower()
    if bdf_lang in _VALID_TRACK_LANGUAGES:
        return bdf_lang
    for candidate in (db.get("languageOverride"), voice.get("languageOverride")):
        mapped = _SVP_LANG_ALIAS.get(str(candidate or "").strip().lower())
        if mapped:
            return mapped
    phoneset_override = str(db.get("phonesetOverride") or voice.get("phonesetOverride") or "").strip().lower()
    return _SVP_PHONESET_LANG.get(phoneset_override)


def _parse_svp_database_language(main_ref: dict[str, Any]) -> str | None:
    """Extract the voicebank's native catalog default language (fallback when lyrics do not decide)."""
    db = main_ref.get("database") if isinstance(main_ref.get("database"), dict) else {}
    voice = main_ref.get("voice") if isinstance(main_ref.get("voice"), dict) else {}
    for candidate in (db.get("language"), voice.get("language")):
        mapped = _SVP_LANG_ALIAS.get(str(candidate or "").strip().lower())
        if mapped:
            return mapped
    phoneset = str(db.get("phoneset") or "").strip().lower()
    return _SVP_PHONESET_LANG.get(phoneset)


def _parse_svp_note_language_override(attrs: dict[str, Any]) -> str | None:
    mapped = _SVP_LANG_ALIAS.get(str(attrs.get("languageOverride") or "").strip().lower())
    if mapped:
        return mapped
    phoneset_override = str(attrs.get("phonesetOverride") or "").strip().lower()
    return _SVP_PHONESET_LANG.get(phoneset_override)


def _detect_track_language(notes: list[Note], *, db_default: str | None = None) -> str:
    sung_notes = [
        n for n in notes
        if (n.lyric or "").strip() and (n.lyric or "").strip().lower() not in _ORDERED_REST_LYRICS and (n.lyric or "").strip() not in {"-", "+"}
    ]
    joined = "".join(n.lyric or "" for n in sung_notes)
    has_kana = any("\u3040" <= ch <= "\u30ff" for ch in joined)
    has_han = any("\u3400" <= ch <= "\u9fff" or "\uf900" <= ch <= "\ufaff" for ch in joined)
    has_latin = any(is_latin_lyric_letter(ch) for ch in joined)
    if has_kana:
        return "ja"
    if has_latin and not has_han:
        return "en"
    if has_han and has_latin:
        return "mixed-yue" if db_default == "yue" else "mixed"
    if has_han:
        phoneme_tokens = {p.symbol for n in sung_notes for p in n.phonemes if p.symbol}
        if phoneme_tokens & _JA_ONLY_PHONEMES:
            return "ja"
        if db_default == "yue":
            return "yue"
        return "zh"
    return db_default or "zh"


def _resolve_svp_track_language(main_ref: dict[str, Any], notes: list[Note]) -> str:
    explicit = _parse_svp_explicit_language(main_ref)
    if explicit:
        return explicit
    db_default = _parse_svp_database_language(main_ref)
    sung_notes = [
        n for n in notes
        if (n.lyric or "").strip() and (n.lyric or "").strip().lower() not in _ORDERED_REST_LYRICS and (n.lyric or "").strip() not in {"-", "+"}
    ]
    if not sung_notes:
        return db_default or "zh"
    note_overrides = {n.language for n in sung_notes if n.language in _VALID_TRACK_LANGUAGES}
    if len(note_overrides) == 1:
        return next(iter(note_overrides))
    return _detect_track_language(notes, db_default=db_default)


MAX_SVP_FILE_BYTES = 64 * 1024 * 1024


def import_svp(path: Path, title: str | None = None) -> Project:
    """Import a Synthesizer V Studio JSON project (.svp) into an BDF Studio Project."""
    path = Path(path)
    try:
        if path.stat().st_size > MAX_SVP_FILE_BYTES:
            raise ValueError("SVP project file exceeds maximum supported size")
        raw = json.loads(path.read_text(encoding="utf-8").lstrip("\ufeff"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise _svp_error(str(exc)) from exc
    if not isinstance(raw, dict) or "tracks" not in raw:
        raise _svp_error("missing tracks")
    if "version" in raw and raw["version"] is not None:
        raw_version = raw["version"]
        if isinstance(raw_version, bool) or not isinstance(raw_version, int) or not 1 <= raw_version <= 200:
            raise _svp_error(f"unsupported SVP version: {raw_version!r}")

    project = Project(title=title or path.stem, ppq=480)
    time_obj = _mapping(raw.get("time") or {}, "time")

    meters = _array(time_obj.get("meter"), "time.meter")
    if meters:
        sigs_by_bar: dict[int, tuple[int, int]] = {}
        for item in meters:
            m = _mapping(item, "meter")
            bar = _int(m.get("index", 0), "meter index")
            num = _int(m.get("numerator", 4), "meter numerator")
            den = _int(m.get("denominator", 4), "meter denominator")
            if bar < 0 or not 1 <= num <= 32 or den not in {1, 2, 4, 8, 16, 32}:
                raise ValueError("invalid SVP project: meter values out of supported range")
            sigs_by_bar[bar] = (num, den)
        if 0 in sigs_by_bar:
            num0, den0 = sigs_by_bar[0]
            project.time_signature = TimeSignature(numerator=num0, denominator=den0)
        project.signature_map = [
            TimeSignaturePoint(bar=bar, numerator=value[0], denominator=value[1])
            for bar, value in sorted(sigs_by_bar.items())
            if bar > 0
        ]

    tempos = _array(time_obj.get("tempo"), "time.tempo")
    if tempos:
        tempos_by_tick: dict[int, float] = {}
        for item in tempos:
            t_item = _mapping(item, "tempo")
            ticks = _ticks_from_blicks(_float(t_item.get("position", 0), "tempo position"))
            bpm = _float(t_item.get("bpm", 120.0), "tempo bpm")
            if ticks < 0 or not 1.0 <= bpm <= 360.0:
                raise ValueError("invalid SVP project: tempo position or BPM out of supported range")
            tempos_by_tick[ticks] = bpm
        if tempos_by_tick:
            ordered_tempos = sorted(tempos_by_tick.items())
            if ordered_tempos[0][0] != 0:
                ordered_tempos.insert(0, (0, 120.0))
            project.tempo_map = [TempoPoint(ticks=tick, bpm=bpm, curve="step") for tick, bpm in ordered_tempos]
            project.bpm = project.tempo_map[0].bpm

    library_groups: dict[str, dict[str, Any]] = {}
    for g in _array(raw.get("library"), "library"):
        if isinstance(g, dict) and g.get("uuid"):
            library_groups[str(g["uuid"])] = g

    for idx, raw_track in enumerate(_array(raw.get("tracks"), "tracks")):
        rt = _mapping(raw_track, f"tracks[{idx}]")
        main_ref = _mapping(rt.get("mainRef") or {}, "mainRef")
        main_group = _mapping(rt.get("mainGroup") or {}, "mainGroup")
        mixer = _mapping(rt.get("mixer") or {}, "mixer")

        # Collect notes & parameters from mainGroup (+ linked library group if empty)
        note_groups: list[tuple[dict[str, Any], int, int]] = [
            (
                main_group,
                _ticks_from_blicks(_float(main_ref.get("blickOffset", 0), "blickOffset")),
                _int(main_ref.get("pitchOffset", 0), "pitchOffset"),
            )
        ]
        for ref in _array(rt.get("groups"), "track groups"):
            if isinstance(ref, dict):
                gid = str(ref.get("groupID") or "")
                if gid in library_groups:
                    note_groups.append(
                        (
                            library_groups[gid],
                            _ticks_from_blicks(_float(ref.get("blickOffset", 0), "group blickOffset")),
                            _int(ref.get("pitchOffset", 0), "group pitchOffset"),
                        )
                    )

        notes: list[Note] = []
        pitch_auto: list[EnvelopePoint] = []
        dyn_auto: list[EnvelopePoint] = []
        tension_auto: list[EnvelopePoint] = []
        air_auto: list[EnvelopePoint] = []
        falsetto_auto: list[EnvelopePoint] = []
        gender_auto: list[EnvelopePoint] = []

        for grp, offset_ticks, pitch_offset in note_groups:
            for raw_n in _array(grp.get("notes"), "group notes"):
                rn = _mapping(raw_n, "note")
                start_ticks = max(0, offset_ticks + _ticks_from_blicks(_float(rn.get("onset", 0), "note onset")))
                dur_ticks = max(1, _ticks_from_blicks(_float(rn.get("duration", UNITS_PER_TICK_AT_PPQ480), "note duration")))
                pitch = max(0, min(127, _int(rn.get("pitch", 60), "note pitch") + pitch_offset))
                lyric = str(rn.get("lyrics", "") or "")
                attrs = rn.get("attributes") if isinstance(rn.get("attributes"), dict) else {}

                vibrato: Vibrato | None = None
                d_vbr = _float(attrs.get("dF0Vbr", 0.0), "dF0Vbr") if attrs.get("dF0Vbr") is not None else 0.0
                if d_vbr > 0.0:
                    note_s = max(1e-3, project.tick_duration_seconds(start_ticks, dur_ticks))
                    f_vbr = max(0.1, _float(attrs.get("fF0Vbr", 5.5), "fF0Vbr")) if attrs.get("fF0Vbr") is not None else 5.5
                    t_start = max(0.0, _float(attrs.get("tF0VbrStart", 0.0), "tF0VbrStart")) if attrs.get("tF0VbrStart") is not None else 0.0
                    vibrato = Vibrato(
                        start_ratio=_clamp(t_start / note_s, 0.0, 1.0),
                        depth_cents=_clamp(d_vbr * 100.0, 5.0, 200.0),
                        frequency_hz=_clamp(f_vbr, 0.1, 20.0),
                    )

                note_obj = Note(
                    start_ticks=start_ticks,
                    duration_ticks=dur_ticks,
                    pitch=pitch,
                    lyric=lyric,
                    language=_parse_svp_note_language_override(attrs),
                    vibrato=vibrato,
                )
                ph_str = str(rn.get("phonemes") or "").strip()
                if ph_str:
                    symbols = [s for s in ph_str.split() if s]
                    dur_ratios = attrs.get("dur") if isinstance(attrs.get("dur"), list) else []
                    note_ms = max(20.0, project.tick_duration_seconds(start_ticks, dur_ticks) * 1000.0)
                    first_vowel_idx = next((idx for idx, sym in enumerate(symbols) if _is_vowel(sym)), None)
                    if (
                        len(dur_ratios) == len(symbols)
                        and first_vowel_idx is not None
                        and first_vowel_idx * 5.0 <= 90.0
                        and all(
                            not isinstance(v, bool) and isinstance(v, int | float) and math.isfinite(float(v)) and float(v) > 0
                            for v in dur_ratios
                        )
                    ):
                        ratio_sum = sum(float(v) for v in dur_ratios)
                        raw_durs = [max(5.0, note_ms * (float(ratio) / ratio_sum)) for ratio in dur_ratios]
                        if first_vowel_idx > 0:
                            pre_durs = list(raw_durs[:first_vowel_idx])
                            pre_total = sum(pre_durs)
                            target_pre = min(90.0, max(40.0, pre_total))
                            if pre_total > 0:
                                scale = target_pre / pre_total
                                pre_durs = [max(5.0, round(d * scale, 2)) for d in pre_durs]
                            cursor_ms = -round(sum(pre_durs), 2)
                            durs = pre_durs + [round(d, 2) for d in raw_durs[first_vowel_idx:]]
                        else:
                            cursor_ms = 0.0
                            durs = [round(d, 2) for d in raw_durs]
                        built: list[Phoneme] = []
                        for ph_idx, (sym, d_ms) in enumerate(zip(symbols, durs, strict=False)):
                            start_ms = 0.0 if ph_idx == first_vowel_idx else round(cursor_ms, 2)
                            duration_ms = round(d_ms, 2)
                            if ph_idx == first_vowel_idx and first_vowel_idx > 0 and built:
                                built[-1].duration_ms = round(max(5.0, -built[-1].start_ms), 2)
                            built.append(
                                Phoneme(
                                    symbol=sym,
                                    start_ms=start_ms,
                                    duration_ms=duration_ms,
                                    is_vowel=_is_vowel(sym),
                                    locked=True,
                                )
                            )
                            cursor_ms = start_ms + duration_ms
                        try:
                            validate_phoneme_timing(built, require_beat_anchor=True)
                            note_obj.phonemes = built
                        except (PhonemeError, ValueError):
                            note_obj.phonemes = build_timed_phonemes_from_symbols(symbols, note_ms)
                    else:
                        note_obj.phonemes = build_timed_phonemes_from_symbols(symbols, note_ms)
                notes.append(note_obj)

            params = _mapping(grp.get("parameters") or {}, "parameters")
            pitch_auto.extend(_parse_svp_curve(params.get("pitchDelta"), lambda v: _clamp(v, -600.0, 600.0), offset_ticks=offset_ticks))
            dyn_auto.extend(_parse_svp_curve(params.get("loudness"), lambda v: _clamp(0.5 + v / 12.0, 0.0, 1.0), offset_ticks=offset_ticks))
            tension_auto.extend(_parse_svp_curve(params.get("tension"), lambda v: _clamp(0.5 + v / 2.0, 0.0, 1.0), offset_ticks=offset_ticks))
            air_auto.extend(_parse_svp_curve(params.get("breathiness"), lambda v: _clamp(0.5 + v / 2.0, 0.0, 1.0), offset_ticks=offset_ticks))
            falsetto_auto.extend(_parse_svp_curve(params.get("voicing"), lambda v: _clamp(0.5 + (1.0 - _clamp(v, 0.0, 1.0)) / 2.0, 0.0, 1.0), offset_ticks=offset_ticks))
            gender_auto.extend(_parse_svp_curve(params.get("gender"), lambda v: _clamp(0.5 + v / 2.0, 0.0, 1.0), offset_ticks=offset_ticks))

        is_inst = _bool(main_ref.get("isInstrumental", False), "mainRef.isInstrumental") and len(notes) == 0
        db_obj = main_ref.get("database") if isinstance(main_ref.get("database"), dict) else {}
        db_name = str(db_obj.get("name") or "")
        gain_db = _float(mixer.get("gainDecibel", 0.0), "mixer.gainDecibel") if mixer.get("gainDecibel") is not None else 0.0
        if gain_db < -1000.0 or gain_db > 1000.0:
            raise ValueError("invalid SVP project: mixer.gainDecibel must be within [-1000, 1000] dB")
        vol = round(_clamp(10.0 ** (gain_db / 20.0), 0.0, 2.0), 6)
        pan = _clamp(_float(mixer.get("pan", 0.0), "mixer.pan") if mixer.get("pan") is not None else 0.0, -1.0, 1.0)

        track = Track(
            name=str(rt.get("name") or f"Track {idx + 1}"),
            type=TrackType.AUDIO if is_inst else TrackType.VOCAL,
            color=_hex_color(rt.get("dispColor")),
            voice_id="zero-shot-reference",
            openutau_singer=db_name,
            language=_resolve_svp_track_language(main_ref, notes),
            mute=_bool(mixer.get("mute", False), "mixer.mute"),
            solo=_bool(mixer.get("solo", False), "mixer.solo"),
            volume=vol,
            pan=pan,
            notes=[] if is_inst else trim_overlapping_monophonic_notes(notes),
        )
        track.automation.pitch_cents = sorted(pitch_auto, key=lambda p: p.ticks)
        track.automation.dynamic = sorted(dyn_auto, key=lambda p: p.ticks)
        track.automation.tension = sorted(tension_auto, key=lambda p: p.ticks)
        track.automation.air = sorted(air_auto, key=lambda p: p.ticks)
        track.automation.falsetto = sorted(falsetto_auto, key=lambda p: p.ticks)
        track.automation.gender = sorted(gender_auto, key=lambda p: p.ticks)
        project.add_track(track)

    return project
