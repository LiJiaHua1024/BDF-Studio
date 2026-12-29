import json
import shutil
import subprocess

import numpy as np
import pytest
import soundfile as sf

from bdf_studio.core import audio


def _write_silence(path, frames, channels=2, sample_rate=8000):
    sf.write(path, np.zeros((frames, channels), dtype=np.float32), sample_rate, subtype="PCM_16")
    return path


def test_read_audio_rejects_files_over_the_decode_budget_before_decoding(tmp_path, monkeypatch):
    path = _write_silence(tmp_path / "long.wav", frames=8001)
    monkeypatch.setattr(audio, "MAX_DECODED_AUDIO_BYTES", 8000 * 2 * 4)

    def _no_decode(*_args, **_kwargs):
        raise AssertionError("the file must be rejected before it is decoded")

    monkeypatch.setattr(audio.sf, "read", _no_decode)
    monkeypatch.setattr(audio, "_read_audio_with_ffmpeg", _no_decode)

    with pytest.raises(audio.AudioTooLargeError, match="too large to load"):
        audio.read_audio(path)


def test_read_audio_accepts_a_file_exactly_at_the_budget(tmp_path, monkeypatch):
    path = _write_silence(tmp_path / "fits.wav", frames=8000)
    monkeypatch.setattr(audio, "MAX_DECODED_AUDIO_BYTES", 8000 * 2 * 4)

    data, sample_rate = audio.read_audio(path)

    assert (data.shape, data.dtype, sample_rate) == ((8000, 2), np.float32, 8000)


@pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="ffmpeg is required")
@pytest.mark.parametrize("duration_reported", [True, False])
def test_ffmpeg_fallback_enforces_the_decode_budget(tmp_path, monkeypatch, duration_reported):
    path = _write_silence(tmp_path / "long.wav", frames=8000 * 5)
    monkeypatch.setattr(audio, "MAX_DECODED_AUDIO_BYTES", 8000 * 2 * 4)
    if not duration_reported:
        real_loads = json.loads

        def _without_duration(text):
            payload = real_loads(text)
            payload.pop("format", None)
            for stream in payload.get("streams", []):
                stream.pop("duration", None)
            return payload

        monkeypatch.setattr(audio.json, "loads", _without_duration)

    with pytest.raises(audio.AudioTooLargeError):
        audio._read_audio_with_ffmpeg(path)


def test_audio_transcription_import_rejects_files_over_the_budget(tmp_path, monkeypatch):
    pytest.importorskip("librosa")
    import librosa

    from bdf_studio.importers.audio import audio_to_midi_notes

    path = _write_silence(tmp_path / "long.wav", frames=8001)
    monkeypatch.setattr(audio, "MAX_DECODED_AUDIO_BYTES", 8000 * 2 * 4)

    def _no_decode(*_args, **_kwargs):
        raise AssertionError("the file must be rejected before it is decoded")

    monkeypatch.setattr(librosa, "load", _no_decode)

    with pytest.raises(audio.AudioTooLargeError):
        audio_to_midi_notes(path)


@pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="ffmpeg is required")
def test_read_audio_loads_a_stream_that_never_recorded_its_length(tmp_path):
    encoded = subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=1", "-f", "flac", "-"],
        capture_output=True,
        timeout=60,
        check=True,
    ).stdout
    path = tmp_path / "piped.flac"
    path.write_bytes(encoded)
    assert sf.info(path).frames >= 2**62, "ffmpeg should not be able to seek back and store the length"

    data, sample_rate = audio.read_audio(path)

    assert (data.shape, data.dtype, sample_rate) == ((44100, 1), np.float32, 44100)


def _voice_trim(path, tmp_path, monkeypatch):
    from bdf_studio.core.voice_library import VoiceLibrary

    library = VoiceLibrary(tmp_path / "voices")
    with path.open("rb") as handle:
        voice = library.create("ref.wav", handle)
    monkeypatch.setattr(audio, "MAX_DECODED_AUDIO_BYTES", 8000)
    library.create_trimmed_copy(voice.id, 0.0, 0.5)


def _voice_upload(path, tmp_path, monkeypatch):
    from bdf_studio.core.voice_library import VoiceLibrary

    monkeypatch.setattr(audio, "MAX_DECODED_AUDIO_BYTES", 8000)
    with path.open("rb") as handle:
        VoiceLibrary(tmp_path / "voices").create("ref.wav", handle)


def _mv_analysis(path, tmp_path, monkeypatch):
    from bdf_studio.core.mv_timeline import analyze_audio

    monkeypatch.setattr(audio, "MAX_DECODED_AUDIO_BYTES", 8000)
    analyze_audio(path)


def _repaint_source(path, tmp_path, monkeypatch):
    from bdf_studio.engines.acestep import _read_audio_with_fallback

    monkeypatch.setattr(audio, "MAX_DECODED_AUDIO_BYTES", 8000)
    _read_audio_with_fallback(path)


@pytest.mark.parametrize("caller", [_voice_upload, _voice_trim, _mv_analysis, _repaint_source])
def test_direct_soundfile_readers_enforce_the_decode_budget(tmp_path, monkeypatch, caller):
    path = _write_silence(tmp_path / "long.wav", frames=8000)

    with pytest.raises(audio.AudioTooLargeError):
        caller(path, tmp_path, monkeypatch)
