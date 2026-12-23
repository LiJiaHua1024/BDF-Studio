"""Truthful bounded vocal-unison editing and layer-mixing helpers.

ACE documents vocal Unison as multiple AI voices in one vocal track, with per-voice
Gain plus global Offset and Spread controls. It does not document numeric ranges,
defaults, layer timing/pan distribution, or the internal choir renderer. BDF Studio
therefore uses explicit bounded approximations for mixing while each voice layer is
still synthesized independently by the real vocal engine.
"""
from __future__ import annotations

import math
from collections.abc import Sequence

import numpy as np

from bdf_studio.core.audio import resample_linear
from bdf_studio.core.models import Project, Track, TrackType, UnisonVoice

MAX_UNISON_VOICES = 8


def _unison_track(project: Project, track_id: str) -> Track:
    track = project.track(track_id)
    if track.type != TrackType.VOCAL:
        raise ValueError("Unison Mode is available only on vocal tracks")
    return track


def validate_unison(track: Track) -> None:
    if not track.unison_enabled:
        return
    if not 1 <= len(track.unison_voices) <= MAX_UNISON_VOICES:
        raise ValueError(f"enabled vocal unison requires 1-{MAX_UNISON_VOICES} voices")
    for voice in track.unison_voices:
        if not str(voice.voice_id).strip():
            raise ValueError("unison voices require a voice id")
        if not 0.0 <= float(voice.gain) <= 2.0:
            raise ValueError("unison voice gain must be within [0, 2]")


def configure_unison(project: Project, track_id: str, enabled=None, offset_ms=None, spread=None) -> Track:
    track = _unison_track(project, track_id)
    if enabled is not None:
        track.unison_enabled = bool(enabled)
        if enabled is False:
            # ACE documents that turning Unison off clears its settings.
            track.unison_voices = []
            track.unison_offset_ms = 12.0
            track.unison_spread = 0.5
    if offset_ms is not None:
        value = float(offset_ms)
        if not 0.0 <= value <= 50.0:
            raise ValueError("unison offset must be within 0-50 ms")
        track.unison_offset_ms = value
    if spread is not None:
        value = float(spread)
        if not 0.0 <= value <= 1.0:
            raise ValueError("unison spread must be normalized in [0, 1]")
        track.unison_spread = value
    if track.unison_enabled and not track.unison_voices:
        track.unison_voices.append(UnisonVoice(voice_id=track.voice_id, reference_voice_path=track.reference_voice_path))
    validate_unison(track)
    project.touch()
    return track


def add_unison_voice(project: Project, track_id: str, voice_id: str, reference_voice_path=None, gain: float = 1.0) -> UnisonVoice:
    track = _unison_track(project, track_id)
    if len(track.unison_voices) >= MAX_UNISON_VOICES:
        raise ValueError(f"at most {MAX_UNISON_VOICES} unison voices are supported")
    voice = UnisonVoice(voice_id=str(voice_id).strip(), reference_voice_path=reference_voice_path, gain=float(gain))
    if not voice.voice_id:
        raise ValueError("unison voice id must not be empty")
    if not 0.0 <= voice.gain <= 2.0:
        raise ValueError("unison voice gain must be within [0, 2]")
    track.unison_voices.append(voice)
    track.unison_enabled = True
    validate_unison(track)
    project.touch()
    return voice


def update_unison_voice(project: Project, track_id: str, voice_id: str, patch: dict) -> UnisonVoice:
    track = _unison_track(project, track_id)
    voice = next((item for item in track.unison_voices if item.id == voice_id), None)
    if voice is None:
        raise KeyError(f"unison voice not found: {voice_id}")
    allowed = {"voice_id", "reference_voice_path", "gain"}
    unknown = sorted(set(patch) - allowed)
    if unknown:
        raise ValueError("unsupported unison voice fields: " + ", ".join(unknown))
    original = voice.model_copy(deep=True)
    try:
        if "voice_id" in patch:
            value = str(patch["voice_id"]).strip()
            if not value:
                raise ValueError("unison voice id must not be empty")
            voice.voice_id = value
        if "reference_voice_path" in patch:
            voice.reference_voice_path = patch["reference_voice_path"]
        if "gain" in patch:
            value = float(patch["gain"])
            if not 0.0 <= value <= 2.0:
                raise ValueError("unison voice gain must be within [0, 2]")
            voice.gain = value
        validate_unison(track)
    except Exception:
        track.unison_voices = [original if item.id == voice_id else item for item in track.unison_voices]
        raise
    project.touch()
    return voice


def delete_unison_voice(project: Project, track_id: str, voice_id: str) -> None:
    track = _unison_track(project, track_id)
    before = len(track.unison_voices)
    track.unison_voices = [voice for voice in track.unison_voices if voice.id != voice_id]
    if len(track.unison_voices) == before:
        raise KeyError(f"unison voice not found: {voice_id}")
    if not track.unison_voices:
        track.unison_enabled = False
    validate_unison(track)
    project.touch()


def duplicate_unison_voice(project: Project, track_id: str, voice_id: str) -> UnisonVoice:
    track = _unison_track(project, track_id)
    index = next((i for i, voice in enumerate(track.unison_voices) if voice.id == voice_id), -1)
    if index < 0:
        raise KeyError(f"unison voice not found: {voice_id}")
    if len(track.unison_voices) >= MAX_UNISON_VOICES:
        raise ValueError(f"at most {MAX_UNISON_VOICES} unison voices are supported")
    source = track.unison_voices[index]
    duplicate = UnisonVoice(voice_id=source.voice_id, reference_voice_path=source.reference_voice_path, gain=source.gain)
    track.unison_voices.insert(index + 1, duplicate)
    track.unison_enabled = True
    validate_unison(track)
    project.touch()
    return duplicate


def reorder_unison_voice(project: Project, track_id: str, voice_id: str, direction: int) -> None:
    track = _unison_track(project, track_id)
    index = next((i for i, voice in enumerate(track.unison_voices) if voice.id == voice_id), -1)
    if index < 0:
        raise KeyError(f"unison voice not found: {voice_id}")
    target = index + (-1 if direction < 0 else 1)
    if not 0 <= target < len(track.unison_voices):
        raise ValueError("unison voice is already at the edge")
    track.unison_voices[index], track.unison_voices[target] = track.unison_voices[target], track.unison_voices[index]
    project.touch()


def unison_preset_snapshot(project: Project, track_id: str) -> dict:
    """Capture the current truthfully editable unison configuration for a local preset."""
    track = _unison_track(project, track_id)
    validate_unison(track)
    if not track.unison_enabled or not track.unison_voices:
        raise ValueError("enable vocal unison with at least one voice before saving a preset")
    return {
        "offset_ms": float(track.unison_offset_ms),
        "spread": float(track.unison_spread),
        "voices": [
            {
                "voice_id": voice.voice_id,
                "reference_voice_path": voice.reference_voice_path,
                "gain": float(voice.gain),
            }
            for voice in track.unison_voices
        ],
    }


def apply_unison_preset(project: Project, track_id: str, preset, *, voice_library=None) -> Track:
    """Apply a local preset as fresh editable rows; preset language/tags remain library metadata."""
    track = _unison_track(project, track_id)
    data = preset if isinstance(preset, dict) else preset.model_dump(mode="json")
    voices = data.get("voices") or []
    if not 1 <= len(voices) <= MAX_UNISON_VOICES:
        raise ValueError(f"unison preset requires 1-{MAX_UNISON_VOICES} voices")
    candidate = track.model_copy(deep=True)
    candidate.unison_enabled = True
    candidate.unison_offset_ms = float(data.get("offset_ms", 12.0))
    candidate.unison_spread = float(data.get("spread", 0.5))
    candidate.unison_voices = [
        UnisonVoice(
            voice_id=str(item.get("voice_id") or "").strip(),
            reference_voice_path=item.get("reference_voice_path"),
            gain=float(item.get("gain", 1.0)),
        )
        for item in voices
    ]
    validate_unison(candidate)
    if voice_library is not None:
        from pathlib import Path
        for row in candidate.unison_voices:
            vid = (row.voice_id or "").strip()
            ref_path = (row.reference_voice_path or "").strip()
            if vid and vid not in {"default", "zero-shot-reference"}:
                found_in_lib = False
                try:
                    found_voice = voice_library.get(vid)
                    found_in_lib = found_voice is not None
                    if not ref_path and getattr(found_voice, "path", None):
                        row.reference_voice_path = found_voice.path
                except KeyError:
                    found_in_lib = False
                if not found_in_lib:
                    ref_exists = bool(ref_path) and Path(ref_path).exists()
                    if not ref_exists:
                        raise ValueError(
                            f"unison preset references missing or deleted voice '{vid}'; update or recreate the preset before applying"
                        )
            elif ref_path and not Path(ref_path).exists():
                raise ValueError(
                    f"unison preset references missing reference audio '{ref_path}'; update or recreate the preset before applying"
                )
    if not 0.0 <= candidate.unison_offset_ms <= 50.0:
        raise ValueError("unison preset offset must be within 0-50 ms")
    if not 0.0 <= candidate.unison_spread <= 1.0:
        raise ValueError("unison preset spread must be normalized in [0, 1]")
    track.unison_enabled = candidate.unison_enabled
    track.unison_offset_ms = candidate.unison_offset_ms
    track.unison_spread = candidate.unison_spread
    track.unison_voices = candidate.unison_voices
    project.touch()
    return track


def layer_positions(count: int, amount: float) -> list[float]:
    """Centered linear distribution used by BDF Studio because ACE internals are undocumented."""
    if count <= 1 or amount == 0:
        return [0.0] * max(1, count)
    return [float(x) for x in np.linspace(-amount / 2.0, amount / 2.0, count)]


def pan_stereo(data: np.ndarray, pan: float) -> np.ndarray:
    from bdf_studio.core.audio import downmix_to_stereo
    data = downmix_to_stereo(data)
    pan = max(-1.0, min(1.0, float(pan)))
    # Equal-power panning keeps center loudness stable.
    angle = (pan + 1.0) * math.pi / 4.0
    return data[:, :2] * np.array([math.cos(angle), math.sin(angle)], dtype=np.float32)


def _apply_unison_micro_variation(data: np.ndarray, sample_rate: int, layer_index: int, count: int) -> np.ndarray:
    """Break static comb filtering across unison layers with zero cumulative timing drift."""
    if count <= 1 or len(data) < 4 or sample_rate < 8000:
        return data
    n = len(data)
    depth_samples = 0.0006 * float(sample_rate)
    lfo_hz = 0.35 + 0.07 * float(layer_index % 5)
    phase = 2.0 * math.pi * float(layer_index) / float(count)
    t = np.arange(n, dtype=np.float64) / float(sample_rate)
    read_pos = np.clip(np.arange(n, dtype=np.float64) + depth_samples * np.sin(2.0 * math.pi * lfo_hz * t + phase), 0.0, float(n - 1))
    idx0 = np.floor(read_pos).astype(np.int64)
    idx1 = np.minimum(idx0 + 1, n - 1)
    frac = (read_pos - idx0).astype(np.float32)[:, None]
    return (data[idx0] * (1.0 - frac) + data[idx1] * frac).astype(np.float32, copy=False)


def mix_unison_layers(layers: Sequence[np.ndarray], sample_rates: Sequence[int], gains: Sequence[float], offset_ms: float, spread: float) -> tuple[np.ndarray, int]:
    """Mix independently rendered unison layers with explicit BDF Studio approximations.

    Offset is distributed symmetrically across the user-ordered voices over ±offset/2;
    Spread is distributed symmetrically over ±spread. Negative offsets trim layer starts
    with a short de-click fade rather than delaying the whole mixed vocal.
    """
    if not layers:
        raise ValueError("unison mixing requires at least one layer")
    if not (len(layers) == len(sample_rates) == len(gains)):
        raise ValueError("unison layer, sample-rate, and gain counts differ")
    sr = int(sample_rates[0])
    count = len(layers)
    offsets = [value / 1000.0 for value in layer_positions(count, float(offset_ms))]
    pans = layer_positions(count, float(spread) * 2.0)
    prepared = []
    max_len = 1
    fade_samples = max(1, int(round(sr * 0.005)))
    for layer_index, (data, source_sr, gain, offset, pan) in enumerate(zip(layers, sample_rates, gains, offsets, pans, strict=False)):
        data = np.asarray(data, dtype=np.float32)
        if data.ndim == 1:
            data = data[:, None]
        if source_sr != sr:
            data = resample_linear(data, int(source_sr), sr)
        shift = int(round(offset * sr))
        if shift < 0:
            data = data[-shift:, :].copy()
            if len(data) > 1 and fade_samples > 1:
                fade_len = min(len(data), fade_samples)
                if float(np.max(np.abs(data[1:fade_len]))) > 1e-6:
                    data[:fade_len, :] *= np.linspace(0.0, 1.0, fade_len, dtype=np.float32)[:, None]
            start = 0
        else:
            start = shift
        if count > 1:
            data = _apply_unison_micro_variation(data, sr, layer_index, count)
        data = pan_stereo(data, pan) * float(gain)
        prepared.append((data, start))
        max_len = max(max_len, start + len(data))
    mixed = np.zeros((max_len, 2), dtype=np.float32)
    for data, start in prepared:
        if len(data):
            mixed[start:start + len(data), :] += data[:, :2]
    if count > 1:
        mixed *= float(1.0 / math.sqrt(float(count)))
    peak = float(np.max(np.abs(mixed))) if mixed.size else 0.0
    if peak > 0.98:
        mixed *= 0.98 / peak
    return mixed, sr
