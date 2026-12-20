from __future__ import annotations

import importlib.util
import math
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
import pytest
from pydantic import ValidationError

from bdf_studio.core.editing import ripple_delete_time_range
from bdf_studio.core.models import (
    AudioClip,
    Project,
    TimeSignature,
    TimeSignaturePoint,
    Track,
    TrackType,
    VideoClip,
)
from bdf_studio.core.sample_library import LocalSampleLibrary
from bdf_studio.core.video import detach_video_audio, reattach_video_audio, update_video_clip
from bdf_studio.core.video_composer import video_composer_range
from bdf_studio.engines import acemusic_flash, acestep, diffsinger, plugins, soulx, speech
from bdf_studio.exporters import video as video_exporter

ROOT = Path(__file__).resolve().parent.parent


def _load_script(rel: str):
    path = ROOT / rel
    spec = importlib.util.spec_from_file_location(path.stem, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_exporters_video_offsets_fades_and_intersection_end(tmp_path: Path):
    src = tmp_path / "src.mp4"
    src.write_bytes(b"fake")
    clip = VideoClip(
        path=str(src),
        start_ticks=0,
        offset_ticks=4800,  # 5.0s at 120 BPM, 480 PPQ
        duration_ticks=4800,  # 5.0s visible
        duration_seconds=10.0,
        width=640,
        height=360,
        scale=1.5,
        fade_in_ms=1000,
        fade_out_ms=1000,
    )
    filt = video_exporter._transformed_picture_filter(
        clip, 640, 360, 640, 360, 30.0, 5.0, 10.0, 5.0, 5.0, 0.0, 0.0, 5.0
    )
    assert "fade=t=in:st=5.000000:d=1.000000:alpha=1" in filt
    assert "fade=t=out:st=9.000000:d=1.000000:alpha=1" in filt

    # Verify intersection_end subtracts source_offset_seconds (so fully-consumed source produces black).
    proj = Project(title="VidOffset", ppq=480, bpm=120)
    proj.video_track.visible = True
    proj.video_track.clip = VideoClip(
        path=str(src),
        start_ticks=0,
        offset_ticks=9600,  # 10.0s offset on a 10.0s file -> 0s remaining
        duration_ticks=4800,
        duration_seconds=10.0,
        width=640,
        height=360,
        has_audio=False,
    )
    captured_cmds: list[list[str]] = []

    def fake_run(cmd, **_kwargs):
        captured_cmds.append(cmd)
        Path(cmd[-1]).write_bytes(b"mp4" * 50)
        return subprocess.CompletedProcess(cmd, 0, "", "")

    out = tmp_path / "out.mp4"
    with (
        patch.object(video_exporter, "probe_video_export_source", return_value={"width": 640, "height": 360, "frame_rate": 30.0, "duration_seconds": 10.0, "codec": "h264"}),
        patch.object(video_exporter, "export_master_wav", side_effect=lambda _p, path, **_kw: Path(path).write_bytes(b"wav")),
        patch.object(video_exporter.subprocess, "run", side_effect=fake_run),
    ):
        video_exporter.export_project_video(proj, out, range_mode="video")

    assert captured_cmds
    assert "color=c=black" in " ".join(captured_cmds[0])


def test_detach_and_reattach_video_audio_preserve_offset_ticks(tmp_path: Path):
    src = tmp_path / "vid.mp4"
    src.write_bytes(b"fake")
    proj = Project(title="DetachOffset", ppq=480, bpm=120)
    proj.video_track.visible = True
    proj.video_track.clip = VideoClip(
        path=str(src),
        start_ticks=0,
        offset_ticks=960,
        duration_ticks=2400,
        duration_seconds=10.0,
        has_audio=True,
    )

    def fake_run(cmd, **_kwargs):
        Path(cmd[-1]).write_bytes(b"wav")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    with patch("bdf_studio.core.video.subprocess.run", side_effect=fake_run):
        detached = detach_video_audio(proj, tmp_path / "media")

    assert detached.offset_ticks == 960
    reattached = reattach_video_audio(proj)
    assert reattached.audio_detached is False
    assert reattached.offset_ticks == 960


def test_video_composer_range_honors_offset_ticks():
    proj = Project(title="ComposerOffset", ppq=480, bpm=120)
    proj.video_track.visible = True
    proj.video_track.clip = VideoClip(
        path="/tmp/fake.mp4",
        start_ticks=0,
        offset_ticks=4800,  # 5.0s
        duration_ticks=4800,  # 5.0s
        duration_seconds=10.0,
    )
    info = video_composer_range(proj, use_loop=False)
    assert math.isclose(info["analysis_source_start_seconds"], 5.0, rel_tol=1e-6)
    assert math.isclose(info["analysis_duration_seconds"], 5.0, rel_tol=1e-6)


def test_sample_library_video_sample_preserves_offset_ticks(tmp_path: Path):
    src = tmp_path / "clip.mp4"
    src.write_bytes(b"video-data")
    lib = LocalSampleLibrary(tmp_path / "samples")
    proj = Project(title="SampleOffset", ppq=480, bpm=120)
    proj.video_track.visible = True
    proj.video_track.clip = VideoClip(
        path=str(src),
        start_ticks=0,
        offset_ticks=1440,
        duration_ticks=2400,
        duration_seconds=10.0,
        width=640,
        height=360,
    )
    saved = lib.save_video_sample(proj, "trimmed-clip")
    assert lib._read(saved["id"])["payload"]["offset_ticks"] == 1440

    target = Project(title="Target", ppq=480, bpm=120)
    inserted = lib.insert_video_sample(target, saved["id"], 480)
    assert inserted["clip"].offset_ticks == 1440


def test_ripple_delete_signature_bar_collision_pops_redundant_point():
    proj = Project(
        title="SigCollision",
        ppq=480,
        bpm=120,
        time_signature=TimeSignature(numerator=4, denominator=4),
        signature_map=[
            TimeSignaturePoint(bar=1, numerator=3, denominator=4),
            TimeSignaturePoint(bar=2, numerator=4, denominator=4),
        ],
    )
    ripple_delete_time_range(proj, 960, 2400)
    assert proj.time_signature.numerator == 4 and proj.time_signature.denominator == 4
    assert proj.signature_map == []


def test_video_clip_finite_validation():
    with pytest.raises(ValidationError):
        VideoClip(path="/tmp/a.mp4", start_ticks=0, duration_ticks=480, duration_seconds=float("inf"))

    proj = Project(title="VidInf", ppq=480, bpm=120)
    proj.video_track.visible = True
    proj.video_track.clip = VideoClip(path="/tmp/a.mp4", start_ticks=0, duration_ticks=480, duration_seconds=5.0)
    for field in ("start_ticks", "fade_in_ticks", "fade_out_ticks", "fade_in_ms", "fade_out_ms"):
        with pytest.raises(ValueError, match="finite"):
            update_video_clip(proj, {field: float("inf")})


def test_engine_wave32_guards(tmp_path: Path):
    # acemusic_flash bpm finiteness
    client = acemusic_flash.AceMusicFlashClient("http://127.0.0.1:1")
    for bad_bpm in (float("nan"), float("inf"), 0.0, -10.0):
        with pytest.raises(acemusic_flash.FlashRequestError, match="bpm"):
            client.create_session(caption="test", bpm=bad_bpm)

    # acestep vocal_to_bgm & instrument_layer bounds
    src_audio = tmp_path / "in.wav"
    src_audio.write_bytes(b"wav")
    engine = acestep.ACEStepEngine(repo_path=tmp_path)
    with pytest.raises(ValueError, match="duration"):
        engine.vocal_to_bgm(src_audio, tmp_path / "o.wav", "cap", float("nan"), 120.0)
    with pytest.raises(ValueError, match="bpm"):
        engine.vocal_to_bgm(src_audio, tmp_path / "o.wav", "cap", 10.0, float("inf"))
    with pytest.raises(ValueError, match="repaint_start_s"):
        engine.instrument_layer(src_audio, tmp_path / "o.wav", "drums", "cap", 10.0, 120.0, repaint_start_s=float("nan"))

    # speech speed finiteness & UUID temp filenames
    sp = speech.PiperSpeechEngine(tmp_path)
    row = SimpleNamespace(voice="v", text="hi", speed=0.0, pitch=0.0, pause_after_ms=0)
    with (
        patch.object(sp, "availability_error", return_value=None),
        patch.dict("sys.modules", {"piper_tts": SimpleNamespace(SynthesisConfig=object)}),
    ):
        with pytest.raises(ValueError, match="speed"):
            sp.synthesize_row_segment(row)

    # soulx _atomic_copy cleans up temporary file on failure
    src_f = tmp_path / "src.bin"
    dst_f = tmp_path / "dst.bin"
    src_f.write_bytes(b"abc")
    with patch.object(soulx, "atomic_replace", side_effect=OSError("disk full")):
        with pytest.raises(OSError, match="disk full"):
            soulx._atomic_copy(src_f, dst_f)
    assert list(tmp_path.glob("*.tmp")) == []

    # plugins _parameter_metadata sanitizes NaN default_raw_value via _scalar
    class _FakeParam:
        name = "Gain"
        python_name = "gain"
        min_value = 0.0
        max_value = 1.0
        step_size = 0.1
        type = float
        is_boolean = False
        is_discrete = False
        valid_values = []
        default_raw_value = float("nan")

    class _FakePlugin:
        parameters = {"gain": _FakeParam()}
        gain = 0.5

    meta, _errs = plugins._parameter_metadata(_FakePlugin())
    assert meta[0]["default_raw_value"] is None


def test_diffsinger_fp16_tmp_uses_uuid_and_cleanup():
    src = Path(diffsinger.__file__).read_text(encoding="utf-8")
    assert 'f".{fp16_path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp"' in src
    assert "tmp_out.unlink(missing_ok=True)" in src


def test_speech_temp_wavs_use_uuid():
    src = Path(speech.__file__).read_text(encoding="utf-8")
    assert 'segment{index}-{time.time_ns()}-{uuid.uuid4().hex[:8]}.wav' in src
    assert 'row{index}-{time.time_ns()}-{uuid.uuid4().hex[:8]}.wav' in src


def test_gpu_scripts_refuse_fixture_mode_before_pop(monkeypatch: pytest.MonkeyPatch):
    for rel in ("scripts/verify_gpu_v02_matrix.py", "scripts/render_gpu_studio_demo.py"):
        mod = _load_script(rel)
        monkeypatch.setenv("BDF_STUDIO_CI_SYNTH_FIXTURE", " 1 ")
        with pytest.raises(RuntimeError, match="fixture mode"):
            mod.reject_fixture_mode()
        assert monkeypatch.setenv is not None
        import os

        assert os.environ.get("BDF_STUDIO_CI_SYNTH_FIXTURE") == " 1 "


def test_release_workflow_avoids_inline_tag_interpolation():
    yml = (ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8")
    assert 'TAG="${{ inputs.tag || github.ref_name }}"' not in yml
    assert 'TAG="${{ steps.stage.outputs.tag }}"' not in yml
    assert 'INPUT_TAG: ${{ inputs.tag }}' in yml
    assert 'TAG: ${{ steps.stage.outputs.tag }}' in yml
    # Keep unused imports referenced cleanly
    assert np.isfinite(1.0) and AudioClip and Track and TrackType
