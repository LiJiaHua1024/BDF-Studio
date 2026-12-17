"""Deterministic vocal render input fingerprints shared with the browser."""
from __future__ import annotations

import json
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from bdf_studio.core.models import Project, Track

FNV_OFFSET = 0xCBF29CE484222325
FNV_PRIME = 0x100000001B3


def _number(value: float) -> str:
    if value == 0:
        return "0"
    # ECMAScript toFixed(9) rounds exact decimal ties away from zero in the
    # JavaScript engines used by the workstation. Python's formatting uses
    # round-half-even instead, so quantize explicitly against the exact binary float.
    quantized = Decimal.from_float(float(value)).quantize(Decimal("0.000000001"), rounding=ROUND_HALF_UP)
    text = format(quantized, "f").rstrip("0").rstrip(".")
    return text if text not in {"", "-0"} else "0"


def canonical_json(value: Any) -> str:
    if value is None:
        return "null"
    if value is True:
        return "true"
    if value is False:
        return "false"
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return _number(value)
    if isinstance(value, (list, tuple)):
        return "[" + ",".join(canonical_json(item) for item in value) + "]"
    if isinstance(value, dict):
        return "{" + ",".join(
            json.dumps(str(key), ensure_ascii=False) + ":" + canonical_json(value[key])
            for key in sorted(value, key=str)
        ) + "}"
    raise TypeError(f"unsupported fingerprint value: {type(value).__name__}")


def fnv1a64(text: str) -> str:
    value = FNV_OFFSET
    for byte in text.encode("utf-8"):
        value ^= byte
        value = (value * FNV_PRIME) & 0xFFFFFFFFFFFFFFFF
    return f"{value:016x}"


def vocal_render_input_hash(project: Project, track: Track) -> str:
    notes = []
    for note in track.active_vocal_notes():
        payload = note.model_dump(mode="json")
        payload.pop("id", None)
        # Clip membership is durable editing structure, not current acoustic render input.
        payload.pop("clip_id", None)
        notes.append(payload)
    breaths = []
    for breath in sorted(track.active_breaths(), key=lambda item: (item.start_ticks, item.duration_ticks, item.id)):
        payload = breath.model_dump(mode="json")
        payload.pop("id", None)
        breaths.append(payload)
    automation = track.active_vocal_automation(copy_points=False).model_dump(mode="json")
    automation.pop("volume", None)
    automation.pop("pan", None)
    if not automation.get("gender"):
        automation.pop("gender", None)
    # Missing and explicit null voicing both mean default voiced behavior. Omit the
    # key so legacy projects keep stable fingerprints and browser/server hashes agree.
    for lane_points in automation.values():
        if isinstance(lane_points, list):
            for point in lane_points:
                if isinstance(point, dict):
                    if point.get("voiced") is None:
                        point.pop("voiced", None)
                    if point.get("absolute_pitch") is None:
                        point.pop("absolute_pitch", None)
    payload = {
        "automation": automation,
        "breaths": breaths,
        "language": track.language,
        "notes": notes,
        "ppq": project.ppq,
        "reference_voice_path": track.reference_voice_path,
        "tempo_map": [point.model_dump(mode="json") for point in project.normalized_tempo_map()],
        "voice_id": track.voice_id,
        "unison_enabled": track.unison_enabled,
        "unison_offset_ms": track.unison_offset_ms,
        "unison_spread": track.unison_spread,
        "unison_voices": [
            {key: value for key, value in voice.model_dump(mode="json").items() if key != "id"}
            for voice in track.unison_voices
        ],
    }
    control_mode = getattr(track, "vocal_control_mode", "auto") or "auto"
    if control_mode != "auto":
        payload["vocal_control_mode"] = control_mode
    pitch_shift = int(getattr(track, "vocal_pitch_shift", 0) or 0)
    if pitch_shift != 0:
        payload["vocal_pitch_shift"] = pitch_shift
    if bool(getattr(track, "vocal_auto_shift", False)):
        payload["vocal_auto_shift"] = True
    vocal_engine = getattr(track, "vocal_engine", "auto") or "auto"
    if vocal_engine != "auto":
        payload["vocal_engine"] = vocal_engine
    ds_vb = getattr(track, "diffsinger_voicebank_id", "") or ""
    if ds_vb:
        payload["diffsinger_voicebank_id"] = ds_vb
    ds_voc = getattr(track, "diffsinger_vocoder_id", "") or ""
    if ds_voc:
        payload["diffsinger_vocoder_id"] = ds_voc
    ds_mix = getattr(track, "diffsinger_speaker_mix", None) or {}
    if ds_mix:
        payload["diffsinger_speaker_mix"] = {str(k): float(v) for k, v in sorted(ds_mix.items())}
    ds_steps = int(getattr(track, "diffsinger_steps", 20) if getattr(track, "diffsinger_steps", 20) is not None else 20)
    if ds_steps != 20:
        payload["diffsinger_steps"] = ds_steps
    ds_depth = float(getattr(track, "diffsinger_depth", 1.0) if getattr(track, "diffsinger_depth", 1.0) is not None else 1.0)
    if abs(ds_depth - 1.0) > 1e-9:
        payload["diffsinger_depth"] = ds_depth
    ds_lang = getattr(track, "diffsinger_language", "") or ""
    if ds_lang:
        payload["diffsinger_language"] = ds_lang
    return fnv1a64(canonical_json(payload))


def instrument_render_input_hash(project: Project, track: Track) -> str:
    """Fingerprint exact neural-instrument inputs, excluding downstream mix/FX state."""
    clips = []
    for clip in sorted(track.midi_clips, key=lambda item: (item.start_ticks, item.id)):
        payload = clip.model_dump(mode="json")
        payload.pop("id", None)
        for note in payload.get("notes", []):
            if isinstance(note, dict):
                note.pop("id", None)
        clips.append(payload)
    payload = {
        "backend": track.instrument_backend,
        "instrument": track.instrument_name,
        "midi_program": track.midi_program,
        "midi_clips": clips,
        "ppq": project.ppq,
        "signature_map": [point.model_dump(mode="json") for point in project.normalized_signature_map()],
        "tempo_map": [point.model_dump(mode="json") for point in project.normalized_tempo_map()],
        "instrument_unison_enabled": track.instrument_unison_enabled,
        "instrument_unison_offset_ms": track.instrument_unison_offset_ms,
        "instrument_unison_spread": track.instrument_unison_spread,
        "instrument_unison_layers": [
            {key: value for key, value in layer.model_dump(mode="json").items() if key != "id"}
            for layer in track.instrument_unison_layers
        ],
    }
    return fnv1a64(canonical_json(payload))
