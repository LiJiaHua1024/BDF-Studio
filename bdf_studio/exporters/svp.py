from __future__ import annotations

import json
import math
import uuid
from pathlib import Path

from bdf_studio.core.models import Project, TrackType
from bdf_studio.core.pitch import pitch_envelope_state
from bdf_studio.core.platform_utils import atomic_write_text
from bdf_studio.core.timing import stepped_tempo_events


def _svp_curve(project: Project, points, mapper) -> dict:
    """Serialize normalized automation as Synthesizer V flattened blick/value pairs."""
    flattened = []
    for point in sorted(points, key=lambda item: item.ticks):
        flattened.extend([_units(project, point.ticks), round(float(mapper(point.value)), 6)])
    return {"mode": "linear", "points": flattened}


def _note_pitch_curve_cents_at_seconds(note, note_start_s: float, time_s: float) -> float:
    curve = note.pitch_curve
    if not curve:
        return 0.0
    offset_ms = (time_s - note_start_s) * 1000.0
    ordered = sorted(curve, key=lambda pt: pt.offset_ms)
    if offset_ms < ordered[0].offset_ms - 1e-6 or offset_ms > ordered[-1].offset_ms + 1e-6:
        return 0.0
    if len(ordered) == 1:
        return float(ordered[0].cents)
    for left, right in zip(ordered, ordered[1:], strict=False):
        if left.offset_ms <= offset_ms <= right.offset_ms:
            span = right.offset_ms - left.offset_ms
            if span <= 1e-9:
                return float(right.cents)
            ratio = (offset_ms - left.offset_ms) / span
            return float(left.cents + (right.cents - left.cents) * ratio)
    return 0.0


def _svp_pitch_curve(project: Project, points, notes) -> dict:
    has_note_curves = bool(notes and any(getattr(n, "pitch_curve", None) for n in notes))
    if not points and not has_note_curves:
        return {"mode": "linear", "points": []}
    if not has_note_curves and not any(getattr(p, "absolute_pitch", None) is not None for p in points):
        return _svp_curve(project, points, lambda value: value)
    ordered = sorted(points, key=lambda item: item.ticks) if points else []
    sample_times_s: set[float] = {float(project.ticks_to_seconds(int(p.ticks))) for p in ordered}
    curved_notes: list[tuple[object, float]] = []
    if has_note_curves:
        for n in notes:
            if not n.pitch_curve:
                continue
            n_start_s = float(project.ticks_to_seconds(n.start_ticks))
            n_end_s = float(project.ticks_to_seconds(n.end_ticks))
            curved_notes.append((n, n_start_s))
            sample_times_s.add(n_start_s)
            sample_times_s.add(n_end_s)
            ordered_curve = sorted(n.pitch_curve, key=lambda pt: pt.offset_ms)
            for pt in ordered_curve:
                sample_times_s.add(max(0.0, n_start_s + float(pt.offset_ms) / 1000.0))
            first_s = max(0.0, n_start_s + float(ordered_curve[0].offset_ms) / 1000.0)
            last_s = max(0.0, n_start_s + float(ordered_curve[-1].offset_ms) / 1000.0)
            if abs(float(ordered_curve[0].cents)) > 1e-6 and first_s > 1e-4:
                sample_times_s.add(max(0.0, first_s - 1e-4))
            if abs(float(ordered_curve[-1].cents)) > 1e-6:
                sample_times_s.add(last_s + 1e-4)
    flattened = []
    for t_s in sorted(sample_times_s):
        tick_f = max(0.0, float(project.seconds_to_ticks_float(t_s)))
        ref = None
        if notes:
            for n in notes:
                if n.start_ticks <= tick_f <= n.end_ticks:
                    ref = float(n.pitch)
                    break
            if ref is None:
                nearest = min(notes, key=lambda n: min(abs(tick_f - n.start_ticks), abs(tick_f - n.end_ticks)))
                ref = float(nearest.pitch)
        if ordered:
            cents, voiced = pitch_envelope_state(ordered, tick_f, ref)
        else:
            cents, voiced = 0.0, True
        if curved_notes:
            for n, n_start_s in curved_notes:
                cents += _note_pitch_curve_cents_at_seconds(n, n_start_s, t_s)
        flattened.extend([_units_float(project, tick_f), round(float(cents if voiced else 0.0), 6)])
    return {"mode": "linear", "points": flattened}


def _centered_unit(value: float) -> float:
    """Map BDF Studio normalized 0..1 automation (0.5 neutral) to SVP -1..1."""
    return max(-1.0, min(1.0, (max(0.0, min(1.0, value)) - 0.5) * 2.0))

UNITS_PER_TICK_AT_PPQ480 = 1_470_000

_SVP_LANGUAGE_BY_CODE = {
    "ja": "japanese",
    "zh": "mandarin",
    "en": "english",
    "yue": "cantonese",
    "mixed": "mandarin",
    "mixed-yue": "cantonese",
}
_SVP_PHONESET_BY_CODE = {
    "ja": "romaji",
    "zh": "xsampa",
    "en": "arpabet",
    "yue": "jyutping",
    "mixed": "xsampa",
    "mixed-yue": "jyutping",
}


def _units(project: Project, ticks: int) -> int:
    return int(round(ticks * UNITS_PER_TICK_AT_PPQ480 * 480 / project.ppq))


def _units_float(project: Project, ticks: float) -> int:
    return int(round(float(ticks) * UNITS_PER_TICK_AT_PPQ480 * 480 / project.ppq))


def export_svp(project: Project, output_path: Path) -> Path:
    """Export a Synthesizer V Studio JSON project (.svp)."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    tracks = []
    for index, track in enumerate(project.tracks):
        is_vocal = track.type == TrackType.VOCAL
        group_uuid = str(uuid.uuid5(uuid.NAMESPACE_URL, f"bdf-studio-svp-group/{project.id}/{track.id}"))
        if is_vocal:
            import numpy as np

            from bdf_studio.core.expression import _ticks_to_seconds_array
            active_notes = track.active_vocal_notes()
            if active_notes:
                bt = np.empty(len(active_notes) * 2, dtype=np.float64)
                for n_i, n_obj in enumerate(active_notes):
                    bt[2 * n_i] = n_obj.start_ticks
                    bt[2 * n_i + 1] = n_obj.start_ticks + n_obj.duration_ticks
                bs = _ticks_to_seconds_array(project, bt)
                note_durs_s = (bs[1::2] - bs[0::2]).tolist()
            else:
                note_durs_s = []
            notes = []
            for note, note_seconds in zip(active_notes, note_durs_s, strict=False):
                phonemes = " ".join(p.symbol for p in note.phonemes)
                attributes: dict[str, object] = {
                    "evenSyllableDuration": False,
                    "tF0Left": 0.04,
                    "tF0Right": 0.04,
                    "dF0Left": 0.0,
                    "dF0Right": 0.0,
                    "dF0Vbr": (note.vibrato.depth_cents / 100.0) if note.vibrato else 0.0,
                    "fF0Vbr": note.vibrato.frequency_hz if note.vibrato else 5.5,
                    "tF0VbrStart": (note.vibrato.start_ratio * note_seconds) if note.vibrato else 0.25,
                }
                if note.phonemes and any(p.locked and p.duration_ms > 0 for p in note.phonemes):
                    positive = [max(5.0, float(p.duration_ms)) for p in note.phonemes]
                    avg_dur = sum(positive) / len(positive)
                    attributes["dur"] = [round(d / avg_dur, 4) for d in positive]
                notes.append(
                    {
                        "musicalType": "singing",
                        "onset": _units(project, note.start_ticks),
                        "duration": _units(project, note.duration_ticks),
                        "lyrics": note.lyric,
                        "phonemes": phonemes,
                        "accent": "",
                        "pitch": note.pitch,
                        "detune": 0,
                        "instantMode": True,
                        "attributes": attributes,
                        "systemAttributes": {},
                        "pitchTakes": {"activeTakeId": 0, "takes": []},
                        "timbreTakes": {"activeTakeId": 0, "takes": []},
                        "expressionTakes": {"activeTakeId": 0, "takes": []},
                    }
                )
            eff_auto = track.active_vocal_automation(copy_points=False)
            group = {
                "uuid": group_uuid,
                "name": track.name,
                "notes": notes,
                "parameters": {
                    "pitchDelta": _svp_pitch_curve(project, eff_auto.pitch_cents, active_notes),
                    "loudness": _svp_curve(project, eff_auto.dynamic, lambda value: (max(0.0, min(1.0, value)) - 0.5) * 12.0),
                    "tension": _svp_curve(project, eff_auto.tension, _centered_unit),
                    "breathiness": _svp_curve(project, eff_auto.air, _centered_unit),
                    "voicing": _svp_curve(
                        project,
                        eff_auto.falsetto,
                        lambda value: 1.0 - max(0.0, (max(0.0, min(1.0, value)) - 0.5) * 2.0),
                    ),
                    "gender": _svp_curve(project, getattr(eff_auto, "gender", []) or [], _centered_unit),
                    "toneShift": {"mode": "linear", "points": []},
                },
            }
        else:
            group = {"uuid": group_uuid, "name": track.name, "notes": [], "parameters": {}}
        lang_code = str(track.language or "zh").strip().lower() or "zh"
        svp_lang = _SVP_LANGUAGE_BY_CODE.get(lang_code, "mandarin")
        svp_phoneset = _SVP_PHONESET_BY_CODE.get(lang_code, "xsampa")
        main_ref = {
            "groupID": group_uuid,
            "blickOffset": 0,
            "blickAbsoluteBegin": 0,
            "pitchOffset": 0,
            "database": {
                "name": track.diffsinger_voicebank_id or track.openutau_singer or "",
                "language": svp_lang,
                "phoneset": svp_phoneset,
                "languageOverride": svp_lang,
                "bdfLanguage": lang_code,
            },
            "voice": {
                "vocalModeParams": {},
                "tension": 0.0,
                "breathiness": 0.0,
                "gender": 0.0,
                "voicing": 1.0,
                "toneShift": 0.0,
            },
            "isInstrumental": not is_vocal,
        }
        track_vol = float(track.volume)
        track_pan = float(track.pan)
        if not math.isfinite(track_vol):
            raise ValueError(f"Track {track.name!r} volume must be finite")
        if not math.isfinite(track_pan):
            raise ValueError(f"Track {track.name!r} pan must be finite")
        raw_color = str(track.color or "").strip().lstrip("#")
        disp_color = raw_color.lower() if len(raw_color) == 6 and all(ch in "0123456789abcdefABCDEF" for ch in raw_color) else "7c5cff"
        tracks.append(
            {
                "name": track.name,
                "dispColor": disp_color,
                "dispOrder": index,
                "renderEnabled": True,
                "mixer": {
                    "gainDecibel": 20 * math.log10(max(track_vol, 0.001)),
                    "pan": track_pan,
                    "mute": track.mute,
                    "solo": track.solo,
                    "display": True,
                },
                "mainGroup": group if is_vocal else {"uuid": group_uuid, "name": track.name, "notes": [], "parameters": {}},
                "mainRef": main_ref,
                "groups": [],
            }
        )
    data = {
        "version": 153,
        "time": {
            "meter": [
                {
                    "index": point.bar,
                    "numerator": point.numerator,
                    "denominator": point.denominator,
                }
                for point in project.normalized_signature_map()
            ],
            "tempo": [
                {"position": _units(project, ticks), "bpm": bpm}
                for ticks, bpm in stepped_tempo_events(project)
            ],
        },
        "library": [],
        "tracks": tracks,
        "renderConfig": {
            "sampleRate": 48000,
            "bitDepth": 24,
            "numChannels": 2,
            "aspirationFormat": "wav",
            "exportMixDown": True,
        },
    }
    atomic_write_text(output_path, json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
    return output_path
