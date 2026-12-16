"""Loop-ready sound post-processing: beat quantization and head/tail self-crossfade.

Upstream ACE-Step exposes no seamless-loop parameter, so loop-readiness is real
documented local DSP. The generated audio is rendered slightly longer than the
beat-quantized loop target; the tail beyond the loop end — the natural
continuation of the final loop frame — is crossfaded over the opening frames,
then the extra tail is cut. The wrap point is therefore exact original-material
continuation, and the first crossfade-length frames blend back into true head
material. This is the standard loop-library production technique; it is not a
claim about proprietary loop-aware generation internals.
"""

from __future__ import annotations

import math

import numpy as np

MIN_LOOP_CROSSFADE_MS = 10.0
MAX_LOOP_CROSSFADE_MS = 2000.0
DEFAULT_LOOP_CROSSFADE_MS = 250.0


def validate_loop_crossfade_ms(value: float) -> float:
    """Validate one finite crossfade length inside the documented bounded range."""
    crossfade = float(value)
    if not math.isfinite(crossfade) or not MIN_LOOP_CROSSFADE_MS <= crossfade <= MAX_LOOP_CROSSFADE_MS:
        raise ValueError(f"loop crossfade must be between {MIN_LOOP_CROSSFADE_MS:.0f} and {MAX_LOOP_CROSSFADE_MS:.0f} ms")
    return crossfade


def beat_quantized_duration_seconds(duration_seconds: float, bpm: float) -> tuple[float, int]:
    """Round one positive duration up to a whole number of beats at the given tempo.

    Returns the quantized duration and beat count. Quantization only ever
    lengthens the generation target so requested content is never silently cut.
    """
    duration = float(duration_seconds)
    tempo = float(bpm)
    if not math.isfinite(duration) or duration <= 0:
        raise ValueError("loop-ready duration must be positive and finite")
    if not math.isfinite(tempo) or tempo <= 0:
        raise ValueError("loop-ready beat alignment requires a positive project tempo")
    beat_seconds = 60.0 / tempo
    beats = max(1, math.ceil(duration / beat_seconds - 1e-9))
    return beats * beat_seconds, beats


def loop_crossfade_frames(crossfade_ms: float, sample_rate: int, loop_frames: int) -> int:
    """Crossfade length in frames, bounded well below the loop length so head material survives."""
    if int(sample_rate) <= 0 or int(loop_frames) <= 0:
        raise ValueError("loop crossfade requires a positive sample rate and frame count")
    frames = int(round(float(crossfade_ms) / 1000.0 * int(sample_rate)))
    if frames < 1:
        raise ValueError("loop crossfade is shorter than one sample at this sample rate")
    if frames * 2 >= int(loop_frames):
        raise ValueError("loop crossfade is too long for the quantized loop duration")
    return frames


def apply_loop_ready_crossfade(audio: np.ndarray, sample_rate: int, loop_frames: int, crossfade_ms: float) -> np.ndarray:
    """Fold continuation tail material over the head and cut to exactly `loop_frames`.

    Input must contain at least `loop_frames + crossfade` frames: the crossfade
    tail beyond the loop end is the natural continuation of the final loop
    frame. Output frame 0 starts as pure continuation (exact wrap continuity)
    and blends into pure head material across the first crossfade frames.
    """
    samples = np.asarray(audio, dtype=np.float32)
    if samples.ndim == 1:
        samples = samples[:, None]
        squeeze = True
    else:
        squeeze = False
    total_loop = int(loop_frames)
    fade = loop_crossfade_frames(crossfade_ms, int(sample_rate), total_loop)
    required = total_loop + fade
    # Allow a 1-frame rounding mismatch when extended duration was rounded independently from loop_frames + fade.
    if samples.shape[0] == required - 1 and fade > 1:
        fade -= 1
        required = total_loop + fade
    if samples.shape[0] < required:
        raise ValueError("loop-ready crossfade requires generated audio longer than the loop by one crossfade length")
    t = np.linspace(0.0, math.pi / 2.0, fade, dtype=np.float32)
    continuation_gain = np.cos(t)[:, None]
    head_gain = np.sin(t)[:, None]
    result = samples[:total_loop].copy()
    # Frame N-1 of the loop is original material; frame 0 after the wrap starts
    # as pure continuation material samples[N], exactly continuing the waveform.
    result[:fade] = samples[total_loop:total_loop + fade] * continuation_gain + samples[:fade] * head_gain
    if squeeze:
        return result[:, 0]
    return result


def loop_boundary_step(audio: np.ndarray) -> float:
    """Maximum absolute sample jump across the loop wrap point, for numeric verification."""
    samples = np.asarray(audio, dtype=np.float32)
    if samples.ndim == 1:
        samples = samples[:, None]
    if samples.shape[0] < 2:
        return 0.0
    return float(np.max(np.abs(samples[-1] - samples[0])))
