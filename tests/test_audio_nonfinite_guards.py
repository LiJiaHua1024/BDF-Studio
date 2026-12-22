"""Regression tests for non-finite audio buffer guards in level and true-peak meters (CORE-SVS-45)."""
from __future__ import annotations

import numpy as np
import pytest

from bdf_studio.core.audio import (
    dbfs,
    integrated_loudness_lufs,
    rms_dbfs,
    true_peak_db,
    true_peak_per_sample,
)
from bdf_studio.core.effects import apply_effect_chain
from bdf_studio.core.models import EffectInstance, LimiterSettings


@pytest.mark.parametrize(
    "bad_samples",
    [
        np.array([0.0, np.nan, 0.25], dtype=np.float32),
        np.array([0.0, np.inf, 0.25], dtype=np.float32),
        np.array([0.0, -np.inf, 0.25], dtype=np.float32),
        np.array([[0.1, 0.2], [0.0, np.nan]], dtype=np.float64),
        np.array([[0.1, 0.2], [np.inf, 0.0]], dtype=np.float64),
    ],
)
def test_audio_meters_reject_non_finite_samples(bad_samples: np.ndarray) -> None:
    msg = "Audio buffer contains non-finite samples"
    with pytest.raises(ValueError, match=msg):
        dbfs(bad_samples)
    with pytest.raises(ValueError, match=msg):
        rms_dbfs(bad_samples)
    with pytest.raises(ValueError, match=msg):
        true_peak_per_sample(bad_samples)
    with pytest.raises(ValueError, match=msg):
        true_peak_db(bad_samples, 48000)
    with pytest.raises(ValueError, match=msg):
        integrated_loudness_lufs(bad_samples, 48000)


def test_audio_meters_preserve_empty_array_semantics() -> None:
    empty_1d = np.zeros(0, dtype=np.float32)
    empty_2d = np.zeros((0, 2), dtype=np.float32)
    for empty in (empty_1d, empty_2d):
        assert dbfs(empty) == -120.0
        assert rms_dbfs(empty) == -120.0
        assert true_peak_db(empty, 48000) == -120.0
        env = true_peak_per_sample(empty)
        assert env.shape == (0,)
        assert env.dtype == np.float64


def test_master_limiter_cannot_be_bypassed_by_inf_or_nan_samples() -> None:
    limiter = EffectInstance(
        type="master_limiter",
        master_limiter=LimiterSettings(gain_db=0.0, ceiling_db=-1.0, attack_ms=1.0, release_ms=100.0),
    )
    corrupted = np.zeros((2048, 2), dtype=np.float32)
    corrupted[512, 0] = np.inf
    with pytest.raises(ValueError, match="Audio buffer contains non-finite samples"):
        apply_effect_chain(corrupted, 48000, [limiter])
