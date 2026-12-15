import numpy as np
import pytest

from bdf_studio.core.audio import normalize_loudness, resample_audio, resample_linear


def _interior_spectrum_db(samples: np.ndarray, sample_rate: int) -> tuple[np.ndarray, np.ndarray]:
    interior = samples[int(0.1 * sample_rate):int(0.9 * sample_rate)]
    window = np.hanning(len(interior))
    spectrum = np.abs(np.fft.rfft(interior * window)) + 1e-12
    freqs = np.fft.rfftfreq(len(interior), 1.0 / sample_rate)
    db = 20.0 * np.log10(spectrum / np.max(spectrum))
    return freqs, db


def test_loudness_normalization_keeps_silence_finite_and_rejects_nonfinite_audio():
    silence = np.zeros((4800, 2), dtype=np.float32)
    normalized = normalize_loudness(silence, 48000)
    assert normalized.dtype == np.float32
    assert np.isfinite(normalized).all()
    assert np.array_equal(normalized, silence)

    for invalid in (np.nan, np.inf, -np.inf):
        samples = silence.copy()
        samples[10, 0] = invalid
        with pytest.raises(ValueError, match="non-finite"):
            normalize_loudness(samples, 48000)


def test_upsample_24k_to_48k_suppresses_imaging_mirror_band():
    src_sr, dst_sr = 24000, 48000
    t = np.arange(src_sr, dtype=np.float64) / src_sr
    tone = (0.5 * np.sin(2 * np.pi * 3000.0 * t)).astype(np.float32)

    upsampled = resample_audio(tone, src_sr, dst_sr)
    assert len(upsampled) == dst_sr
    freqs, db = _interior_spectrum_db(upsampled, dst_sr)
    mirror_peak_db = float(np.max(db[(freqs >= 12000.0) & (freqs <= 24000.0)]))
    assert mirror_peak_db < -70.0


def test_upsample_24k_to_48k_preserves_high_consonant_passband():
    src_sr, dst_sr = 24000, 48000
    t = np.arange(src_sr, dtype=np.float64) / src_sr
    tone = (0.5 * np.sin(2 * np.pi * 8000.0 * t)).astype(np.float32)

    upsampled = resample_linear(tone, src_sr, dst_sr)
    src_rms = float(np.sqrt(np.mean(np.square(tone[int(0.1 * src_sr):int(0.9 * src_sr)]))))
    dst_rms = float(np.sqrt(np.mean(np.square(upsampled[int(0.1 * dst_sr):int(0.9 * dst_sr)]))))
    level_diff_db = 20.0 * np.log10(max(dst_rms, 1e-9) / max(src_rms, 1e-9))
    assert abs(level_diff_db) <= 0.5


def test_downsample_48k_to_16k_suppresses_aliasing():
    src_sr, dst_sr = 48000, 16000
    t = np.arange(src_sr, dtype=np.float64) / src_sr
    high_tone = (0.5 * np.sin(2 * np.pi * 15000.0 * t)).astype(np.float32)

    downsampled = resample_audio(high_tone, src_sr, dst_sr)
    assert len(downsampled) == dst_sr
    src_rms = float(np.sqrt(np.mean(np.square(high_tone[int(0.1 * src_sr):int(0.9 * src_sr)]))))
    alias_rms = float(np.sqrt(np.mean(np.square(downsampled[int(0.1 * dst_sr):int(0.9 * dst_sr)]))))
    alias_db = 20.0 * np.log10(max(alias_rms, 1e-12) / src_rms)
    assert alias_db < -65.0


def test_resample_audio_handles_stereo_shapes_empty_and_identity():
    t = np.arange(4410, dtype=np.float32) / 44100.0
    left = np.sin(2 * np.pi * 440.0 * t)
    right = 0.25 * np.cos(2 * np.pi * 880.0 * t)
    stereo = np.stack([left, right], axis=1).astype(np.float32)

    converted = resample_audio(stereo, 44100, 48000)
    assert converted.shape == (4800, 2)
    assert converted.dtype == np.float32
    assert float(np.max(np.abs(converted[:, 0]))) > float(np.max(np.abs(converted[:, 1]))) * 2.5

    mono_out = resample_audio(left, 44100, 48000)
    assert mono_out.shape == (4800,)
    assert np.allclose(mono_out, resample_linear(left, 44100, 48000))

    same = resample_audio(stereo, 44100, 44100)
    assert np.array_equal(same, stereo)

    empty_2d = np.zeros((0, 2), dtype=np.float32)
    assert resample_audio(empty_2d, 44100, 48000).shape == (0, 2)
    assert resample_audio(np.zeros((0,), dtype=np.float32), 24000, 48000).shape == (0,)

    with pytest.raises(ValueError, match="positive"):
        resample_audio(left, 0, 48000)
