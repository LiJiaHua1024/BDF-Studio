from pathlib import Path

import numpy as np
import soundfile as sf

from bdf_studio.engines.acestep import fit_audio_duration


def _write_wav(path: Path, seconds: float, sample_rate: int = 8000) -> None:
    frames = int(seconds * sample_rate)
    audio = np.full((frames, 2), 0.25, dtype=np.float32)
    sf.write(str(path), audio, sample_rate)


def test_fit_audio_duration_trims_quantized_ace_overshoot(tmp_path):
    path = tmp_path / "out.wav"
    _write_wav(path, 5.12)

    fit_audio_duration(path, 4.25)

    info = sf.info(str(path))
    assert info.frames / info.samplerate == 4.25


def test_fit_audio_duration_zero_pads_short_quantized_ace_output(tmp_path):
    path = tmp_path / "out.wav"
    _write_wav(path, 3.84)

    fit_audio_duration(path, 4.25)

    info = sf.info(str(path))
    assert info.frames / info.samplerate == 4.25
    audio, _ = sf.read(str(path), always_2d=True)
    assert np.max(np.abs(audio[int(3.84 * 8000):])) == 0
