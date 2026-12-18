"""Bounded chroma-based musical-key estimation for enhancement conditioning.

This is a documented Krumhansl-Schmuckler-style analysis: a mean chromatogram of
the audio is correlated against the classic major/minor templates in all twelve
rotations, and the best rotation wins. Confidence combines the winning Pearson
correlation with its margin over the runner-up. The result is honest signal
analysis used only to pre-fill ACE-Step `keyscale` conditioning; it is not ACE
proprietary analysis and low-confidence harmonic content yields no key at all.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import numpy as np

from bdf_studio.core.audio import read_audio

# Krumhansl-Schmuckler probe-tone profiles, indexed by pitch class relative to
# the tonic (C major template starts at pitch class C=0).
_MAJOR_PROFILE = np.array([6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88], dtype=np.float64)
_MINOR_PROFILE = np.array([6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17], dtype=np.float64)

_PITCH_CLASS_NAMES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]

# Documented acceptance thresholds. The winning correlation must show real
# template structure and beat the runner-up by a meaningful margin; ambiguous or
# noise-like chroma yields no key rather than a fabricated one.
MIN_KEY_CORRELATION = 0.45
MIN_KEY_MARGIN = 0.025
# Near-uniform chroma (chromatic clusters, dense noise-like mixtures) carries no
# tonal centre regardless of spurious template correlation; tonal music measured
# in calibration sits at or below ~3.1 of the 3.585-bit maximum.
MAX_KEY_ENTROPY_BITS = 3.4


@dataclass(frozen=True)
class KeyEstimate:
    """One key-detection result. `keyscale` is empty when no confident key exists."""

    keyscale: str
    confidence: float
    correlation: float
    margin: float
    mode: str
    tonic_pc: int


def _pearson(x: np.ndarray, y: np.ndarray) -> float:
    x_centered = x - float(np.mean(x))
    y_centered = y - float(np.mean(y))
    denom = float(np.linalg.norm(x_centered) * np.linalg.norm(y_centered))
    if denom <= 1e-12:
        return 0.0
    return float(np.dot(x_centered, y_centered) / denom)


def chromatogram(samples: np.ndarray, sample_rate: int, frame_size: int = 8192, hop_size: int = 4096) -> np.ndarray:
    """Return the energy-weighted mean 12-bin chromatogram of mono-mixed audio.

    STFT magnitudes are mapped onto pitch classes by nearest MIDI note. Frames
    with negligible energy are excluded so silence/noise cannot dominate the
    average with numerical debris.
    """
    if sample_rate <= 0 or frame_size <= 0 or hop_size <= 0:
        raise ValueError("chromatogram requires positive sample rate and frame sizes")
    mono = np.asarray(samples, dtype=np.float64)
    if mono.ndim == 2:
        mono = mono.mean(axis=1)
    if mono.size < frame_size:
        raise ValueError("audio too short for chroma analysis")
    window = np.hanning(frame_size)
    frames = []
    for start in range(0, mono.size - frame_size + 1, hop_size):
        frames.append(mono[start:start + frame_size] * window)
    if not frames:
        raise ValueError("audio too short for chroma analysis")
    spectrum = np.abs(np.fft.rfft(np.stack(frames), axis=1)) ** 2
    freqs = np.fft.rfftfreq(frame_size, d=1.0 / float(sample_rate))
    # Restrict to the musical fundamental range; energy outside it (deep sub
    # bass, high noise) does not carry reliable tonal-centre information.
    valid = (freqs >= 55.0) & (freqs <= 4000.0)
    freq_valid = freqs[valid]
    midi = np.round(69.0 + 12.0 * np.log2(freq_valid / 440.0)).astype(int)
    pitch_classes = np.mod(midi, 12)
    chroma_frames = np.zeros((spectrum.shape[0], 12), dtype=np.float64)
    spec_valid = spectrum[:, valid]
    for pc in range(12):
        cols = spec_valid[:, pitch_classes == pc]
        if cols.size:
            chroma_frames[:, pc] = cols.mean(axis=1)
    energy = chroma_frames.sum(axis=1)
    floor = max(float(energy.max(initial=0.0)) * 1e-4, 1e-9)
    active = energy >= floor
    if not bool(active.any()):
        raise ValueError("audio has no measurable harmonic energy")
    return chroma_frames[active].mean(axis=0)


def estimate_key_from_chroma(chroma: np.ndarray) -> KeyEstimate:
    """Correlate one mean chromatogram with all 24 Krumhansl-Schmuckler rotations."""
    chroma = np.asarray(chroma, dtype=np.float64)
    if chroma.shape != (12,) or not np.isfinite(chroma).all():
        raise ValueError("chroma must be a finite 12-bin vector")
    if float(chroma.sum()) <= 1e-9:
        raise ValueError("chroma has no energy")
    best: tuple[float, int, str] | None = None
    second = -1.0
    for pc in range(12):
        rotated = np.roll(chroma, -pc)
        for profile, mode in ((_MAJOR_PROFILE, "major"), (_MINOR_PROFILE, "minor")):
            correlation = _pearson(rotated, profile)
            if best is None or correlation > best[0]:
                if best is not None:
                    second = max(second, best[0])
                best = (correlation, pc, mode)
            else:
                second = max(second, correlation)
    assert best is not None
    correlation, tonic_pc, mode = best
    margin = correlation - max(second, -1.0)
    total = float(chroma.sum())
    probabilities = chroma[chroma > 0] / total
    entropy_bits = float(-(probabilities * np.log2(probabilities)).sum())
    # Confidence blends absolute template fit with decisiveness over the runner-up.
    # A perfect unambiguous match approaches 1.0; borderline or ambiguous fits fall off.
    decisiveness = min(1.0, max(0.0, margin / 0.15))
    confidence = max(0.0, min(1.0, correlation * (0.5 + 0.5 * decisiveness)))
    accepted = correlation >= MIN_KEY_CORRELATION and margin >= MIN_KEY_MARGIN and entropy_bits <= MAX_KEY_ENTROPY_BITS
    keyscale = f"{_PITCH_CLASS_NAMES[tonic_pc]} {mode}" if accepted else ""
    return KeyEstimate(
        keyscale=keyscale,
        confidence=round(confidence, 4),
        correlation=round(correlation, 4),
        margin=round(margin, 4),
        mode=mode,
        tonic_pc=tonic_pc,
    )


def detect_audio_key(path: Path) -> KeyEstimate:
    """Estimate the musical key of one audio file; failures raise actionable errors."""
    samples, sample_rate = read_audio(Path(path))
    chroma = chromatogram(samples, sample_rate)
    return estimate_key_from_chroma(chroma)


def valid_user_keyscale(value: str) -> str:
    """Normalize/validate a user-specified key override against the upstream contract."""
    text = " ".join(str(value or "").strip().split())
    if not text:
        return ""
    parts = text.split(" ")
    if len(parts) != 2:
        raise ValueError("key override must look like 'C major' or 'F# minor'")
    note, mode = parts[0], parts[1].lower()
    if mode not in {"major", "minor"}:
        raise ValueError("key override mode must be major or minor")
    letter = note[0].upper()
    accidental = note[1:] if len(note) > 1 else ""
    accidental = accidental.replace("♯", "#").replace("♭", "b")
    if letter not in {"A", "B", "C", "D", "E", "F", "G"} or accidental not in {"", "#", "b"}:
        raise ValueError("key override must use A–G with optional #/b accidental")
    # Upstream accepts all 7 letters x 5 accidentals x 2 modes (even E#/Cb),
    # so no enharmonic pitch-class restriction is applied here.
    return f"{letter}{accidental} {mode}"
