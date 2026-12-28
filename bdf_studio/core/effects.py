"""Truthful built-in mixer effect processing shared by exports and validation."""
from __future__ import annotations

import math
from collections.abc import Iterable
from functools import lru_cache

import numpy as np

try:
    from numba import njit
except ModuleNotFoundError:
    def njit(*args, **kwargs):
        if args and callable(args[0]) and len(args) == 1 and not kwargs:
            return args[0]
        return lambda fn: fn
from scipy.signal import fftconvolve, lfilter

from bdf_studio.core.audio import true_peak_db, true_peak_per_sample
from bdf_studio.core.models import (
    CompressorSettings,
    EffectInstance,
    EQ3Band,
    ReverbSettings,
    TrackType,
)
from bdf_studio.engines import plugins as plugin_host


def effect_is_processing(effect: EffectInstance) -> bool:
    return bool(effect.active and not effect.bypassed)


def _rbj_peaking(sample_rate: int, band: EQ3Band) -> tuple[np.ndarray, np.ndarray]:
    frequency = min(float(band.frequency_hz), sample_rate * 0.45)
    gain = float(band.gain_db)
    q = float(band.q)
    if not math.isfinite(q) or q <= 0.0:
        raise ValueError("EQ band Q must be finite and positive")
    amplitude = 10.0 ** (gain / 40.0)
    omega = 2.0 * math.pi * frequency / sample_rate
    sine = math.sin(omega)
    cosine = math.cos(omega)
    alpha = sine / (2.0 * q)
    b0 = 1.0 + alpha * amplitude
    b1 = -2.0 * cosine
    b2 = 1.0 - alpha * amplitude
    a0 = 1.0 + alpha / amplitude
    a1 = -2.0 * cosine
    a2 = 1.0 - alpha / amplitude
    return np.array([b0 / a0, b1 / a0, b2 / a0], dtype=np.float64), np.array([1.0, a1 / a0, a2 / a0], dtype=np.float64)


def _rbj_shelf(sample_rate: int, band: EQ3Band, high: bool) -> tuple[np.ndarray, np.ndarray]:
    frequency = min(float(band.frequency_hz), sample_rate * 0.45)
    gain = float(band.gain_db)
    amplitude = 10.0 ** (gain / 40.0)
    omega = 2.0 * math.pi * frequency / sample_rate
    sine = math.sin(omega)
    cosine = math.cos(omega)
    # WebAudio shelf filters expose a fixed slope rather than a user Q. Match that
    # real playback behavior with the standard S=1 RBJ shelf instead of pretending
    # the ACE shelf-Q control is implemented.
    alpha = sine / math.sqrt(2.0)
    beta = 2.0 * math.sqrt(amplitude) * alpha
    if high:
        b0 = amplitude * ((amplitude + 1.0) + (amplitude - 1.0) * cosine + beta)
        b1 = -2.0 * amplitude * ((amplitude - 1.0) + (amplitude + 1.0) * cosine)
        b2 = amplitude * ((amplitude + 1.0) + (amplitude - 1.0) * cosine - beta)
        a0 = (amplitude + 1.0) - (amplitude - 1.0) * cosine + beta
        a1 = 2.0 * ((amplitude - 1.0) - (amplitude + 1.0) * cosine)
        a2 = (amplitude + 1.0) - (amplitude - 1.0) * cosine - beta
    else:
        b0 = amplitude * ((amplitude + 1.0) - (amplitude - 1.0) * cosine + beta)
        b1 = 2.0 * amplitude * ((amplitude - 1.0) - (amplitude + 1.0) * cosine)
        b2 = amplitude * ((amplitude + 1.0) - (amplitude - 1.0) * cosine - beta)
        a0 = (amplitude + 1.0) + (amplitude - 1.0) * cosine + beta
        a1 = -2.0 * ((amplitude - 1.0) + (amplitude + 1.0) * cosine)
        a2 = (amplitude + 1.0) + (amplitude - 1.0) * cosine - beta
    return np.array([b0 / a0, b1 / a0, b2 / a0], dtype=np.float64), np.array([1.0, a1 / a0, a2 / a0], dtype=np.float64)


def apply_eq3(data: np.ndarray, sample_rate: int, effect: EffectInstance) -> np.ndarray:
    if data.ndim == 1:
        data = data[:, None]
    if not len(data):
        return data.astype(np.float32, copy=False)
    assert effect.eq3 is not None
    settings = effect.eq3
    processed = data.astype(np.float64, copy=False)
    for band, kind in ((settings.low, "low"), (settings.mid, "mid"), (settings.high, "high")):
        if abs(float(band.gain_db)) < 1e-12:
            continue
        b, a = _rbj_peaking(sample_rate, band) if kind == "mid" else _rbj_shelf(sample_rate, band, kind == "high")
        processed = lfilter(b, a, processed, axis=0)
    return np.asarray(processed, dtype=np.float32)




def _compressor_gain_reduction_db(level_db: np.ndarray, settings: CompressorSettings) -> np.ndarray:
    over = level_db - float(settings.threshold_db)
    ratio_scale = 1.0 - 1.0 / float(settings.ratio)
    knee = float(settings.knee_db)
    if knee <= 1e-9:
        return np.maximum(0.0, over) * ratio_scale
    reduction = np.zeros_like(over, dtype=np.float64)
    hard = over >= knee / 2.0
    soft = (over > -knee / 2.0) & ~hard
    reduction[hard] = over[hard] * ratio_scale
    reduction[soft] = ((over[soft] + knee / 2.0) ** 2) / (2.0 * knee) * ratio_scale
    return reduction


@njit(cache=True)
def _smooth_compressor_reduction(target: np.ndarray, attack_coeff: float, release_coeff: float) -> np.ndarray:
    smoothed = np.empty_like(target)
    current = 0.0
    for index in range(len(target)):
        value = target[index]
        coeff = attack_coeff if value > current else release_coeff
        current = coeff * current + (1.0 - coeff) * value
        smoothed[index] = current
    return smoothed


def apply_vocal_compressor(data: np.ndarray, sample_rate: int, effect: EffectInstance) -> np.ndarray:
    if data.ndim == 1:
        data = data[:, None]
    if not len(data):
        return data.astype(np.float32, copy=False)
    assert effect.vocal_compressor is not None
    settings = effect.vocal_compressor
    source = data.astype(np.float64, copy=False)
    peak = np.max(np.abs(source), axis=1)
    level_db = 20.0 * np.log10(np.maximum(peak, 1e-7))
    target = _compressor_gain_reduction_db(level_db, settings)
    attack_coeff = math.exp(-1.0 / max(1.0, sample_rate * float(settings.attack_ms) / 1000.0))
    release_coeff = math.exp(-1.0 / max(1.0, sample_rate * float(settings.release_ms) / 1000.0))

    smoothed = _smooth_compressor_reduction(target, attack_coeff, release_coeff)
    gain = 10.0 ** ((float(settings.makeup_db) - smoothed) / 20.0)
    return np.asarray(source * gain[:, None], dtype=np.float32)


@njit(cache=True)
def _limiter_reduction_envelope(required: np.ndarray, attack_coeff: float, release_coeff: float) -> np.ndarray:
    backward = np.empty_like(required)
    current = 0.0
    for index in range(len(required) - 1, -1, -1):
        value = required[index]
        current = max(value, attack_coeff * current)
        backward[index] = current
    envelope = np.empty_like(required)
    current = 0.0
    for index in range(len(required)):
        value = backward[index]
        current = max(value, release_coeff * current)
        envelope[index] = current
    return envelope


def apply_master_limiter(data: np.ndarray, sample_rate: int, effect: EffectInstance) -> np.ndarray:
    if data.ndim == 1:
        data = data[:, None]
    if not len(data):
        return data.astype(np.float32, copy=False)
    assert effect.master_limiter is not None
    settings = effect.master_limiter
    gained = data.astype(np.float64, copy=False) * (10.0 ** (float(settings.gain_db) / 20.0))
    peak = true_peak_per_sample(gained, oversample=4)
    level_db = 20.0 * np.log10(np.maximum(peak, 1e-7))
    ceiling_db = float(settings.ceiling_db)
    required = np.maximum(0.0, level_db - ceiling_db)
    attack_coeff = math.exp(-1.0 / max(1.0, sample_rate * float(settings.attack_ms) / 1000.0))
    release_coeff = math.exp(-1.0 / max(1.0, sample_rate * float(settings.release_ms) / 1000.0))
    reduction = _limiter_reduction_envelope(np.asarray(required, dtype=np.float64), attack_coeff, release_coeff)
    limited = np.asarray(gained * (10.0 ** (-reduction / 20.0))[:, None], dtype=np.float32)
    safe_ceiling_db = ceiling_db - 0.05
    measured_tp = true_peak_db(limited, sample_rate, oversample=4)
    if measured_tp > safe_ceiling_db:
        limited = np.asarray(
            limited.astype(np.float64) * (10.0 ** ((safe_ceiling_db - measured_tp - 1e-4) / 20.0)),
            dtype=np.float32,
        )
    return limited


# ACE documents only the intent of these one-click vocal curves, not their
# coefficients. These are explicit BDF Studio approximations made from stable RBJ
# shelves/bells; they are real processing, not proprietary-curve clones.
_VOCAL_EQ_PRESETS = {
    "choir": (
        ("lowshelf", 180.0, 2.2, 0.707),
        ("peaking", 380.0, 1.2, 0.9),
        ("highshelf", 7800.0, -1.0, 0.707),
    ),
    "backing": (
        ("lowshelf", 180.0, -1.5, 0.707),
        ("peaking", 2600.0, -2.2, 0.9),
        ("highshelf", 7600.0, -3.0, 0.707),
    ),
    "lead": (
        ("lowshelf", 150.0, -0.8, 0.707),
        ("peaking", 2800.0, 2.4, 0.85),
        ("highshelf", 7200.0, 1.3, 0.707),
    ),
    "bright": (
        ("lowshelf", 170.0, -1.0, 0.707),
        ("peaking", 4800.0, 1.2, 0.8),
        ("highshelf", 7000.0, 3.8, 0.707),
    ),
}


def apply_vocal_eq(data: np.ndarray, sample_rate: int, effect: EffectInstance) -> np.ndarray:
    if data.ndim == 1:
        data = data[:, None]
    if not len(data):
        return data.astype(np.float32, copy=False)
    assert effect.vocal_eq is not None
    processed = data.astype(np.float64, copy=False)
    for kind, frequency, gain, q in _VOCAL_EQ_PRESETS[effect.vocal_eq.preset]:
        band = EQ3Band(frequency_hz=frequency, gain_db=gain, q=q)
        b, a = _rbj_peaking(sample_rate, band) if kind == "peaking" else _rbj_shelf(sample_rate, band, kind == "highshelf")
        processed = lfilter(b, a, processed, axis=0)
    return np.asarray(processed, dtype=np.float32)


def _rbj_crossover(sample_rate: int, frequency_hz: float, high: bool) -> tuple[np.ndarray, np.ndarray]:
    frequency = min(float(frequency_hz), sample_rate * 0.45)
    omega = 2.0 * math.pi * frequency / sample_rate
    sine = math.sin(omega)
    cosine = math.cos(omega)
    alpha = sine / math.sqrt(2.0)
    if high:
        b0 = (1.0 + cosine) / 2.0
        b1 = -(1.0 + cosine)
        b2 = b0
    else:
        b0 = (1.0 - cosine) / 2.0
        b1 = 1.0 - cosine
        b2 = b0
    a0 = 1.0 + alpha
    a1 = -2.0 * cosine
    a2 = 1.0 - alpha
    return np.array([b0 / a0, b1 / a0, b2 / a0], dtype=np.float64), np.array([1.0, a1 / a0, a2 / a0], dtype=np.float64)


def apply_vocal_deesser(data: np.ndarray, sample_rate: int, effect: EffectInstance) -> np.ndarray:
    if data.ndim == 1:
        data = data[:, None]
    if not len(data):
        return data.astype(np.float32, copy=False)
    assert effect.vocal_deesser is not None
    settings = effect.vocal_deesser
    source = data.astype(np.float64, copy=False)
    low_b, low_a = _rbj_crossover(sample_rate, settings.frequency_hz, False)
    high_b, high_a = _rbj_crossover(sample_rate, settings.frequency_hz, True)
    # Cascade two 2nd-order Butterworth filters to form a 4th-order Linkwitz-Riley (LR4)
    # crossover so low + high sums to an exact 0 dB all-pass response with no phase notch at fc.
    low = lfilter(low_b, low_a, lfilter(low_b, low_a, source, axis=0), axis=0)
    high = lfilter(high_b, high_a, lfilter(high_b, high_a, source, axis=0), axis=0)
    if settings.listen:
        return np.asarray(high, dtype=np.float32)

    peak = np.max(np.abs(high), axis=1)
    level_db = 20.0 * np.log10(np.maximum(peak, 1e-7))
    # ACE exposes no ratio/envelope knobs. These fixed values are explicit
    # BDF Studio vocal-de-essing internals, not a claim about proprietary ACE DSP.
    detector = CompressorSettings(threshold_db=settings.threshold_db, ratio=6.0, attack_ms=2.0, release_ms=80.0, makeup_db=0.0, knee_db=6.0)
    target = _compressor_gain_reduction_db(level_db, detector)
    attack_coeff = math.exp(-1.0 / max(1.0, sample_rate * detector.attack_ms / 1000.0))
    release_coeff = math.exp(-1.0 / max(1.0, sample_rate * detector.release_ms / 1000.0))
    reduction = _smooth_compressor_reduction(target, attack_coeff, release_coeff)
    compressed_high = high * (10.0 ** (-reduction / 20.0))[:, None]
    return np.asarray(low + compressed_high, dtype=np.float32)


_REVERB_PRESETS = {
    "room": (0.45, 5.0, 0.62),
    "hall": (1.6, 2.9, 0.48),
    "church": (2.8, 2.0, 0.72),
    "cinematic": (4.2, 1.45, 0.66),
}

_TAIL_SILENCE_FLOOR = 1e-6


@lru_cache(maxsize=32)
def _cached_reverb_impulse(preset: str, sample_rate: int) -> np.ndarray:
    duration, decay, damping = _REVERB_PRESETS[preset]
    length = max(32, int(round(duration * sample_rate)))
    t = np.arange(length, dtype=np.float64) / sample_rate
    rng = np.random.default_rng({"room": 7101, "hall": 7102, "church": 7103, "cinematic": 7104}[preset])
    impulse = rng.standard_normal((length, 2)) * np.exp(-decay * t)[:, None]
    # Exponential noise alone is unnaturally bright; a deterministic one-pole
    # damping filter gives each space a stable darker/brighter tail without
    # pretending to reproduce ACE's proprietary impulse responses.
    alpha = float(np.clip(damping, 0.05, 0.95))
    if length > 1:
        b = np.array([1.0 - alpha], dtype=np.float64)
        a = np.array([1.0, -alpha], dtype=np.float64)
        impulse[1:], _ = lfilter(b, a, impulse[1:], axis=0, zi=alpha * impulse[0:1])
    # Sparse early reflections provide spatial onset before the diffuse tail.
    for delay, gain in ((0.011, 0.42), (0.023, 0.28), (0.037, 0.18)):
        pos = int(delay * sample_rate)
        if pos < length:
            impulse[pos] += np.array([gain, gain * 0.82])
    peak = np.max(np.abs(impulse))
    if peak > 0:
        impulse /= peak
    return impulse.astype(np.float32)


def reverb_impulse_response(settings: ReverbSettings, sample_rate: int) -> np.ndarray:
    return _cached_reverb_impulse(settings.preset, int(sample_rate)).copy()


def _reverb_convolution_scale(impulse: np.ndarray) -> float:
    """Equal-power convolution gain matching WebAudio ConvolverNode loudness.

    Peak-normalizing a multi-second diffuse noise IR leaves its L2 norm at
    +25 to +31 dB, causing offline reverb/room inserts to overpower dry stems.
    Scaling by ``0.5 / sqrt(mean_channel_energy)`` keeps 100% wet vocal and
    broadband convolution near unity loudness across all presets.
    """
    ir = impulse.astype(np.float64, copy=False)
    channels = ir.shape[1] if ir.ndim > 1 else 1
    mean_channel_energy = float(np.sum(np.square(ir))) / max(1, channels)
    if mean_channel_energy <= 1e-18:
        return 1.0
    return 0.5 / math.sqrt(mean_channel_energy)


def studio_reverb_tail_samples(effect: EffectInstance, sample_rate: int) -> int:
    """Maximum non-zero decay extension added by an active studio_reverb instance."""
    if not effect_is_processing(effect) or effect.type != "studio_reverb" or effect.studio_reverb is None:
        return 0
    if float(effect.studio_reverb.wet_percent) <= 1e-9:
        return 0
    duration, _decay, _damping = _REVERB_PRESETS[effect.studio_reverb.preset]
    return max(32, int(round(duration * sample_rate))) - 1


def effect_chain_tail_samples(effects: Iterable[EffectInstance], sample_rate: int) -> int:
    """Maximum convolution tail extension contributed by active reverb inserts in a chain."""
    return sum(studio_reverb_tail_samples(effect, sample_rate) for effect in effects)


def room_effect_tail_samples(room_size: str, room_distance: float, track_type, sample_rate: int) -> int:
    """Maximum convolution + pre-delay tail extension contributed by vocal room placement."""
    if track_type != TrackType.VOCAL and track_type != "vocal":
        return 0
    if not math.isfinite(float(room_distance)):
        return 0
    distance = float(np.clip(room_distance, 0.0, 1.0))
    if 0.30 * distance <= 1e-9:
        return 0
    preset, meters = _ROOM_SIZE_PRESETS.get(str(room_size), _ROOM_SIZE_PRESETS["studio_8"])
    duration, _decay, _damping = _REVERB_PRESETS[preset]
    ir_length = max(32, int(round(duration * sample_rate)))
    delay = int(round((distance * meters / 343.0) * sample_rate))
    return delay + ir_length - 1


def _finalize_reverb_tail(output: np.ndarray, dry_length: int, sample_rate: int) -> np.ndarray:
    """Trim sub-floor reverb tail padding and apply a short click-free fade-out if needed."""
    if len(output) <= dry_length:
        return output
    tail = output[dry_length:]
    peak_per_sample = np.max(np.abs(tail), axis=1)
    audible = np.flatnonzero(peak_per_sample > _TAIL_SILENCE_FLOOR)
    if not len(audible):
        return output[:dry_length]
    keep_tail = int(audible[-1]) + 1
    trimmed = output[: dry_length + keep_tail]
    if float(np.max(np.abs(trimmed[-1]))) > 1e-5:
        fade_samples = min(keep_tail, max(1, int(round(0.005 * sample_rate))))
        if fade_samples > 1:
            trimmed = trimmed.copy()
            trimmed[-fade_samples:] *= np.linspace(1.0, 0.0, fade_samples, dtype=trimmed.dtype)[:, None]
    return trimmed


def apply_studio_reverb(
    data: np.ndarray,
    sample_rate: int,
    effect: EffectInstance,
    *,
    preserve_tail: bool = False,
) -> np.ndarray:
    if data.ndim == 1:
        data = data[:, None]
    if not len(data):
        return data.astype(np.float32, copy=False)
    assert effect.studio_reverb is not None
    settings = effect.studio_reverb
    wet_amount = float(settings.wet_percent) / 100.0
    if wet_amount <= 1e-9:
        return data.astype(np.float32, copy=False)
    impulse = reverb_impulse_response(settings, sample_rate)
    impulse = impulse.astype(np.float64) * _reverb_convolution_scale(impulse)
    source = data.astype(np.float64, copy=False)
    dry_length = len(source)
    if source.shape[1] == 1:
        mono_wet_in = source[:, 0] * (1.0 / math.sqrt(2.0))
        wet_left = fftconvolve(mono_wet_in, impulse[:, 0], mode="full")
        wet_right = fftconvolve(mono_wet_in, impulse[:, 1], mode="full")
        if not preserve_tail:
            wet_left = wet_left[:dry_length]
            wet_right = wet_right[:dry_length]
        wet = np.column_stack([wet_left, wet_right])
        source = np.column_stack([source[:, 0], source[:, 0]])
    else:
        channels = [
            fftconvolve(source[:, channel], impulse[:, min(channel, impulse.shape[1] - 1)], mode="full")
            for channel in range(source.shape[1])
        ]
        if not preserve_tail:
            channels = [channel_data[:dry_length] for channel_data in channels]
        wet = np.column_stack(channels)
    if preserve_tail:
        mixed = wet * wet_amount
        mixed[:dry_length] += source[:, :wet.shape[1]] * (1.0 - wet_amount)
        if source.shape[1] > wet.shape[1]:
            extra = np.zeros((len(mixed), source.shape[1] - wet.shape[1]), dtype=mixed.dtype)
            extra[:dry_length] = source[:, wet.shape[1]:] * (1.0 - wet_amount)
            mixed = np.column_stack([mixed, extra])
        mixed = _finalize_reverb_tail(mixed, dry_length, sample_rate)
    else:
        mixed = source[:, :wet.shape[1]] * (1.0 - wet_amount) + wet * wet_amount
        if source.shape[1] > wet.shape[1]:
            mixed = np.column_stack([mixed, source[:, wet.shape[1]:] * (1.0 - wet_amount)])
    return np.asarray(mixed, dtype=np.float32)


_ROOM_SIZE_PRESETS = {
    "studio_8": ("room", 8.0),
    "choir_16": ("hall", 16.0),
    "church_30": ("church", 30.0),
}


def _stereo_pan(data: np.ndarray, pan_value: float) -> np.ndarray:
    """WebAudio StereoPannerNode semantics for static room positioning."""
    pan = max(-1.0, min(1.0, float(pan_value)))
    mono = data.ndim == 1 or data.shape[1] == 1
    x = (pan + 1.0) / 2.0 if mono else (pan + 1.0 if pan <= 0.0 else pan)
    gain_left = math.cos(x * math.pi / 2.0)
    gain_right = math.sin(x * math.pi / 2.0)
    if mono:
        source = data if data.ndim == 1 else data[:, 0]
        return np.stack([source * gain_left, source * gain_right], axis=1).astype(np.float32)
    stereo = np.asarray(data[:, :2], dtype=np.float32)
    left = stereo[:, 0]
    right = stereo[:, 1]
    if pan <= 0.0:
        return np.stack([left + right * gain_left, right * gain_right], axis=1).astype(np.float32)
    return np.stack([left * gain_left, right + left * gain_right], axis=1).astype(np.float32)


def apply_room_effect(
    data: np.ndarray,
    sample_rate: int,
    room_size: str,
    room_x: float,
    room_distance: float,
    track_type,
    *,
    preserve_tail: bool = False,
) -> np.ndarray:
    """Position a vocal in the shared room with explicit BDF Studio approximations.

    ACE documents the marker/room-size interaction but not its proprietary DSP.
    This implementation uses distance-dependent level, wet-only acoustic delay,
    deterministic convolution, and width narrowing. At the backward-compatible
    default distance 0 it is exactly transparent.
    """
    if track_type != TrackType.VOCAL and track_type != "vocal":
        return data.astype(np.float32, copy=False)
    if data.ndim == 1:
        data = data[:, None]
    if not len(data):
        return np.zeros((0, 2), dtype=np.float32) if data.shape[1] <= 2 else data.astype(np.float32, copy=False)
    if not math.isfinite(float(room_distance)) or not math.isfinite(float(room_x)):
        raise ValueError("room placement parameters must be finite")
    distance = float(np.clip(room_distance, 0.0, 1.0))
    if distance <= 1e-9 and abs(float(room_x)) <= 1e-9:
        return data.astype(np.float32, copy=False)
    preset, meters = _ROOM_SIZE_PRESETS.get(str(room_size), _ROOM_SIZE_PRESETS["studio_8"])
    source = data.astype(np.float64, copy=False)
    if source.shape[1] == 1:
        source = np.column_stack([source[:, 0], source[:, 0]])
    else:
        source = source[:, :2]
    dry_length = len(source)
    wet_amount = 0.30 * distance
    if wet_amount > 1e-9:
        impulse = reverb_impulse_response(ReverbSettings(preset=preset), sample_rate)
        impulse = impulse.astype(np.float64) * _reverb_convolution_scale(impulse)
        delay = int(round((distance * meters / 343.0) * sample_rate))
        if delay:
            impulse = np.concatenate([np.zeros((delay, impulse.shape[1]), dtype=impulse.dtype), impulse], axis=0)
        channels = [
            fftconvolve(source[:, channel], impulse[:, channel], mode="full")
            for channel in range(2)
        ]
        if not preserve_tail:
            channels = [channel_data[:dry_length] for channel_data in channels]
        wet = np.column_stack(channels)
        mixed = wet * wet_amount
        mixed[:dry_length] += source * (1.0 - wet_amount)
    else:
        mixed = source.copy()
    mixed *= 10.0 ** ((-8.0 * distance) / 20.0)
    width_scale = 1.0 - 0.35 * distance
    panned = _stereo_pan(mixed, float(np.clip(room_x, -1.0, 1.0)) * width_scale)
    if preserve_tail and wet_amount > 1e-9:
        return _finalize_reverb_tail(panned, dry_length, sample_rate)
    return panned


def apply_effect_chain(
    data: np.ndarray,
    sample_rate: int,
    effects: Iterable[EffectInstance],
    *,
    preserve_tail: bool = False,
) -> np.ndarray:
    processed = data
    for effect in effects:
        if not effect_is_processing(effect):
            continue
        if effect.type == "eq3":
            processed = apply_eq3(processed, sample_rate, effect)
        elif effect.type == "vocal_compressor":
            processed = apply_vocal_compressor(processed, sample_rate, effect)
        elif effect.type == "studio_reverb":
            processed = apply_studio_reverb(processed, sample_rate, effect, preserve_tail=preserve_tail)
        elif effect.type == "vocal_deesser":
            processed = apply_vocal_deesser(processed, sample_rate, effect)
        elif effect.type == "vocal_eq":
            processed = apply_vocal_eq(processed, sample_rate, effect)
        elif effect.type == "master_limiter":
            processed = apply_master_limiter(processed, sample_rate, effect)
        elif effect.type == "external_plugin":
            processed = plugin_host.process_external_plugin_effect(effect, processed, sample_rate, preserve_tail=preserve_tail)
        else:
            raise ValueError(f"unsupported effect type: {effect.type}")
    return processed
