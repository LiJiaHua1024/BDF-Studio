from __future__ import annotations

import importlib.util
import math
import subprocess
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pytest

from bdf_studio.core.editing import ripple_delete_time_range
from bdf_studio.core.models import (
    AudioClip,
    MidiClip,
    MidiNote,
    Project,
    TempoPoint,
    Track,
    TrackType,
    VideoClip,
    VocalClip,
)
from bdf_studio.core.video import probe_video
from bdf_studio.core.video_composer import video_composer_range
from bdf_studio.engines import acemusic_flash, acestep, diffsinger, plugins, vram
from bdf_studio.exporters import master as master_exporter
from bdf_studio.exporters import video as video_exporter
from bdf_studio.server.app import merge_atomic_video_state

ROOT = Path(__file__).resolve().parent.parent


def _load_script(rel: str):
    path = ROOT / rel
    spec = importlib.util.spec_from_file_location(path.stem, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_merge_atomic_video_state_preserves_non_audio_tracks_after_reattach():
    detached_audio = AudioClip(id="clip_det", path="/tmp/d.wav", start_ticks=0, duration_ticks=480)
    current = Project(title="Reattach", ppq=480, bpm=120)
    current.video_track.visible = True
    current.video_track.clip = VideoClip(
        id="vid_1",
        path="/tmp/v.mp4", start_ticks=0, duration_ticks=480, duration_seconds=2.0, has_audio=True,
        audio_detached=False, detached_clip_id=None,
    )
    incoming = Project(title="Reattach", ppq=480, bpm=120)
    incoming.video_track.visible = True
    incoming.video_track.clip = VideoClip(
        id="vid_1",
        path="/tmp/v.mp4", start_ticks=0, duration_ticks=480, duration_seconds=2.0, has_audio=True,
        audio_detached=True, detached_clip_id=detached_audio.id,
    )
    t_det = Track(id="t_det", name="Detached", type=TrackType.AUDIO, clips=[detached_audio])
    t_empty = Track(id="t_empty", name="Empty", type=TrackType.AUDIO)
    t_midi = Track(
        id="t_midi",
        name="MIDI",
        type=TrackType.MIDI,
        midi_clips=[MidiClip(start_ticks=0, duration_ticks=480, notes=[MidiNote(pitch=60, start_ticks=0, duration_ticks=240, velocity=100)])],
    )
    t_vocal = Track(
        id="t_vocal",
        name="Vocal",
        type=TrackType.VOCAL,
        vocal_clips=[VocalClip(start_ticks=0, duration_ticks=480)],
    )
    incoming.tracks = [t_det, t_empty, t_midi, t_vocal]

    merged = merge_atomic_video_state(current, incoming)
    ids = {t.id for t in merged.tracks}
    assert ids == {"t_empty", "t_midi", "t_vocal"}


def test_video_offset_ticks_uses_seconds_between_ticks_under_tempo_map(tmp_path: Path):
    src = tmp_path / "vid.mp4"
    src.write_bytes(b"mp4")
    # 120 BPM on [0, 1920), 60 BPM on [1920, inf).
    # Video at start_ticks=2400 with offset_ticks=480 -> [1920, 2400] at 60 BPM = 1.0s (NOT 0.5s).
    proj = Project(
        title="TempoOffset",
        ppq=480,
        bpm=120,
        tempo_map=[TempoPoint(ticks=1920, bpm=60, curve="step")],
    )
    proj.video_track.visible = True
    proj.video_track.clip = VideoClip(
        path=str(src),
        start_ticks=2400,
        offset_ticks=480,
        duration_ticks=480,
        duration_seconds=5.0,
        has_audio=True,
    )
    info = video_composer_range(proj, use_loop=False)
    assert math.isclose(info["analysis_source_start_seconds"], 1.0, rel_tol=1e-6)

    # Verify master exporter slices at 1.0s (sample index 1000 at sr=1000).
    sr = 1000
    pcm = np.arange(5000, dtype=np.float32)[:, None]
    with patch.object(master_exporter, "_decode_embedded_video_audio", return_value=pcm):
        buf, out_sr = master_exporter._embedded_video_audio_buffer(proj, sr)
    assert out_sr == sr
    assert buf is not None
    expected_offset = int(round(proj.ticks_to_seconds(2400) * sr))
    assert math.isclose(float(buf[expected_offset, 0]), 1000.0 * 0.8, rel_tol=1e-4)


def test_ripple_delete_clamps_surviving_audio_clip_fades():
    proj = Project(title="AudioFadeClamp", ppq=480, bpm=120)
    track = Track(
        name="A",
        type=TrackType.AUDIO,
        clips=[AudioClip(path="/tmp/a.wav", start_ticks=0, duration_ticks=1920, fade_in_ticks=1000, fade_out_ticks=1000)],
    )
    proj.tracks = [track]
    ripple_delete_time_range(proj, 480, 1920)
    clip = proj.tracks[0].clips[0]
    assert clip.duration_ticks == 480
    assert clip.fade_in_ticks == 480
    assert clip.fade_out_ticks == 0


def test_non_finite_loop_and_na_probe_duration(tmp_path: Path):
    f = tmp_path / "v.mp4"
    f.write_bytes(b"data")
    proj = Project(title="BadLoop", ppq=480, bpm=120, metadata={"playback_loop": {"start": float("nan"), "end": 480}})
    proj.video_track.visible = True
    proj.video_track.clip = VideoClip(path=str(f), start_ticks=0, duration_ticks=480, duration_seconds=5.0)
    with pytest.raises(ValueError, match="playback_loop"):
        video_exporter.video_export_range_ticks(proj, "loop")
    with pytest.raises(ValueError, match="playback_loop"):
        video_composer_range(proj, use_loop=True)

    payload = '{"format": {"duration": "N/A"}, "streams": [{"codec_type": "video", "duration": "3.5", "width": 640, "height": 360}]}'
    with patch("bdf_studio.core.video.subprocess.run", return_value=subprocess.CompletedProcess([], 0, payload, "")):
        meta = probe_video(f)
    assert math.isclose(meta["duration_seconds"], 3.5, rel_tol=1e-6)


def test_domain6_wave33_guards(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    src_audio = tmp_path / "in.wav"
    src_audio.write_bytes(b"wav")
    engine = acestep.ACEStepEngine(repo_path=tmp_path)

    with pytest.raises(ValueError, match="bpm"):
        engine.text_to_music(tmp_path / "o.wav", "cap", 10.0, float("nan"))
    with pytest.raises(ValueError, match="bpm"):
        engine.cover_generate(src_audio, tmp_path / "o.wav", "cap", 0.5, bpm=float("nan"))
    with pytest.raises(ValueError, match="bpm"):
        engine.vocal_to_bgm(src_audio, tmp_path / "o.wav", "cap", 10.0, 0.2)
    with pytest.raises(ValueError, match="-1"):
        engine.repaint(src_audio, tmp_path / "o.wav", -1.0, 5.0, "cap")
    with pytest.raises(ValueError, match="-1"):
        engine.instrument_layer(src_audio, tmp_path / "o.wav", "drums", "cap", 10.0, 120.0, repaint_start_s=-1.0, repaint_end_s=5.0)

    # fit_audio_duration ignores NaN/Inf cleanly without crashing
    acestep.fit_audio_duration(src_audio, float("nan"))
    acestep.fit_audio_duration(src_audio, float("inf"))

    # fit_wav_to_duration rejects NaN/Inf/<=0
    for bad in (float("nan"), float("inf"), 0.0, -1.0):
        with pytest.raises(acemusic_flash.FlashRequestError, match="target_seconds"):
            acemusic_flash.fit_wav_to_duration(src_audio, bad)

    # diffsinger depth finiteness check present
    ds_src = Path(diffsinger.__file__).read_text(encoding="utf-8")
    assert 'if not math.isfinite(req_depth) or req_depth <= 0.0:' in ds_src

    # plugins BDF_STUDIO_PLUGIN_TAIL_SECONDS=nan fallback
    plugins_src = Path(plugins.__file__).read_text(encoding="utf-8")
    assert "if not math.isfinite(requested_limit):" in plugins_src

    # VRAMManager rejects NaN budget / estimated_gb / already_resident_gb / preferred_gb
    with pytest.raises(ValueError, match="budget_gb"):
        vram.VRAMManager(budget_gb=float("nan"))
    mgr = vram.VRAMManager(budget_gb=12.0)
    with pytest.raises(ValueError, match="estimated_gb"):
        with mgr.acquire("test", float("nan")):
            pass
    with pytest.raises(ValueError, match="already_resident_gb"):
        with mgr.acquire("test", 1.0, already_resident_gb=float("nan")):
            pass
    with pytest.raises(ValueError, match="preferred_gb"):
        with mgr.acquire("test", 1.0, preferred_gb=float("inf")):
            pass

    # GPU scripts reject BDF_STUDIO_CI_SYNTH_FIXTURE=1
    for rel in ("scripts/verify_local_gpu.py", "scripts/verify_gpu_comprehensive.py"):
        src = (ROOT / rel).read_text(encoding="utf-8")
        assert 'if (os.environ.pop("BDF_STUDIO_CI_SYNTH_FIXTURE", None) or "").strip() == "1":' in src

    # release.yml validates TAG
    yml = (ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8")
    assert "^[A-Za-z0-9][A-Za-z0-9._-]*$" in yml
    assert monkeypatch is not None
