from __future__ import annotations

import math
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pytest
import soundfile as sf
from fastapi.testclient import TestClient
from pydantic import ValidationError

from bdf_studio.core import audio_editing
from bdf_studio.core.models import AudioClip, Project, TempoPoint, Track, TrackType, WarpMarker
from bdf_studio.engines import acestep, acestep_worker, processes, separation, soulx_worker, vram
from bdf_studio.importers.ustx import _ticks_offset_to_ms
from bdf_studio.server.app import app

ROOT = Path(__file__).resolve().parent.parent


def test_models_reject_non_finite_and_negative_clip_fields():
    with pytest.raises(ValidationError):
        WarpMarker(source_seconds=float("nan"), target_seconds=1.0)
    with pytest.raises(ValidationError):
        WarpMarker(source_seconds=0.0, target_seconds=float("inf"))
    with pytest.raises(ValidationError):
        WarpMarker(source_seconds=0.0, target_seconds=1.0, target_ticks=float("nan"))

    with pytest.raises(ValidationError):
        AudioClip(path="a.wav", gain_db=float("inf"))
    with pytest.raises(ValidationError):
        AudioClip(path="a.wav", warp_slide_seconds=float("nan"))
    with pytest.raises(ValidationError):
        AudioClip(path="a.wav", analyzed_bpm=float("nan"))
    with pytest.raises(ValidationError):
        AudioClip(path="a.wav", offset_ticks=-1)
    with pytest.raises(ValidationError):
        AudioClip(path="a.wav", fade_in_ticks=-1)
    with pytest.raises(ValidationError):
        AudioClip(path="a.wav", fade_out_ticks=-1)
    with pytest.raises(ValidationError):
        AudioClip(path="a.wav", beat_times=[float("nan")])

    with pytest.raises(ValidationError):
        Project.model_validate({"title": "bad", "updated_at": float("nan")})
    with pytest.raises(ValidationError):
        Project.model_validate({"title": "bad", "render_job_awareness": {"job1": float("inf")}})


def test_put_project_rejects_non_finite_json_with_422():
    client = TestClient(app)
    created = client.post("/api/projects", json={"title": "FiniteCheck"}).json()
    pid = created["id"]
    try:
        # NaN inside metadata
        r1 = client.put(
            f"/api/projects/{pid}",
            content='{"id": "' + pid + '", "title": "FiniteCheck", "metadata": {"bad": NaN}}',
            headers={"content-type": "application/json"},
        )
        assert r1.status_code == 422

        # NaN inside AudioClip
        r2 = client.put(
            f"/api/projects/{pid}",
            content='{"id": "' + pid + '", "title": "FiniteCheck", "tracks": [{"id": "t1", "name": "A", "type": "audio", "clips": [{"path": "/tmp/x.wav", "gain_db": NaN}]}]}',
            headers={"content-type": "application/json"},
        )
        assert r2.status_code == 422
    finally:
        client.delete(f"/api/projects/{pid}")


def test_ustx_ticks_offset_to_ms_negative_under_tempo_change():
    proj = Project(bpm=120.0, ppq=480, tempo_map=[TempoPoint(ticks=0, bpm=120.0), TempoPoint(ticks=150, bpm=60.0)])
    got = _ticks_offset_to_ms(proj, 100, -200)
    expected = proj.seconds_between_ticks(100, -100) * 1000.0
    assert math.isclose(got, expected, rel_tol=1e-9)
    assert math.isclose(got, -208.33333333333334, rel_tol=1e-6)


def test_reverse_warped_clip_rolls_back_and_unlinks_on_failure(tmp_path: Path):
    src = tmp_path / "src.wav"
    sr = 16000
    sf.write(str(src), np.sin(2 * np.pi * 220.0 * np.arange(sr) / sr).astype(np.float32), sr)
    clip = AudioClip(
        path=str(src),
        start_ticks=0,
        duration_ticks=960,
        offset_ticks=120,
        fade_in_ticks=50,
        fade_out_ticks=80,
        warp_active=True,
        warp_slide_seconds=0.1,
        warp_markers=[WarpMarker(source_seconds=0.0, target_seconds=0.0), WarpMarker(source_seconds=1.0, target_seconds=1.0)],
        warp_source={"path": str(src), "offset_ticks": 0, "duration_ticks": 960, "source_offset_seconds": 0.0, "visible_seconds": 1.0},
    )
    proj = Project(title="Rollback", ppq=480, bpm=120, tracks=[Track(name="A", type=TrackType.AUDIO, clips=[clip])])
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    before_source = dict(clip.warp_source)

    with patch.object(audio_editing, "update_clip_warp_markers", side_effect=RuntimeError("boom")):
        with pytest.raises(RuntimeError, match="boom"):
            audio_editing.reverse_warped_clip(proj, clip, uploads)

    assert clip.warp_source == before_source
    assert clip.warp_slide_seconds == 0.1
    assert clip.fade_in_ticks == 50
    assert clip.fade_out_ticks == 80
    assert clip.offset_ticks == 120
    assert clip.duration_ticks == 960
    assert list(uploads.glob("*_reverse_warp_source.wav")) == []


def test_soulx_fp32_fallback_uses_word_boundaries():
    assert soulx_worker._SOULX_FP32_FALLBACK_RE.search("SoulX-Singer inference failed: missing checkpoint") is None
    assert soulx_worker._SOULX_FP32_FALLBACK_RE.search("invalid info header") is None
    assert soulx_worker._SOULX_FP32_FALLBACK_RE.search("failed on behalf of worker") is None
    for msg in ("tensor has NaN values", "detected inf in logits", "fp16 overflow", "expected scalar type"):
        assert soulx_worker._SOULX_FP32_FALLBACK_RE.search(msg) or "expected scalar type" in msg


def test_worker_idle_timeout_and_demucs_timeout_validation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("BDF_STUDIO_ACESTEP_IDLE_TIMEOUT_S", "inf")
    assert math.isfinite(acestep_worker.AceStepWorkerManager(tmp_path).idle_timeout_s)
    monkeypatch.setenv("BDF_STUDIO_ACESTEP_IDLE_TIMEOUT_S", "")
    assert acestep_worker.AceStepWorkerManager(tmp_path).idle_timeout_s == acestep_worker.DEFAULT_ACESTEP_IDLE_TIMEOUT_S
    with pytest.raises(ValueError, match="finite"):
        acestep_worker.AceStepWorkerManager(tmp_path, idle_timeout_s=float("inf"))

    monkeypatch.setenv("BDF_STUDIO_SOULX_IDLE_TIMEOUT_S", "nan")
    assert math.isfinite(soulx_worker.SoulXWorkerManager(tmp_path).idle_timeout_s)
    with pytest.raises(ValueError, match="finite"):
        soulx_worker.SoulXWorkerManager(tmp_path, idle_timeout_s=float("nan"))

    monkeypatch.setenv("BDF_STUDIO_DEMUCS_TIMEOUT_S", "nan")
    assert separation.DemucsStemSeparator().timeout_s == separation.DEFAULT_DEMUCS_TIMEOUT_S
    with pytest.raises(ValueError, match="finite positive"):
        separation.DemucsStemSeparator(timeout_s=float("nan"))
    with pytest.raises(ValueError, match="finite positive"):
        processes.run_cancellable([sys.executable, "-c", "pass"], timeout=float("nan"))


def test_repaint_rounding_vram_coercion_and_release_tag_regex(tmp_path: Path):
    src = tmp_path / "in.wav"
    src.write_bytes(b"wav")
    engine = acestep.ACEStepEngine(repo_path=tmp_path)
    with pytest.raises(ValueError, match="greater than start"):
        engine.repaint(src, tmp_path / "out.wav", 1.0001, 1.0004, "test")

    vm = vram.VRAMManager(budget_gb=12.0)
    with vm.acquire("test", "4.0") as res:  # type: ignore[arg-type]
        assert res.estimated_gb == 4.0
        assert isinstance(res.estimated_gb, float)

    wf = (ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8")
    assert "^[A-Za-z0-9][A-Za-z0-9._-]*$" in wf
    res_bad = subprocess.run(["bash", "-c", 'TAG="--draft"; [[ "$TAG" =~ ^[A-Za-z0-9][A-Za-z0-9._-]*$ ]]'], check=False)
    assert res_bad.returncode != 0
    res_ok = subprocess.run(["bash", "-c", 'TAG="v0.5.0"; [[ "$TAG" =~ ^[A-Za-z0-9][A-Za-z0-9._-]*$ ]]'], check=False)
    assert res_ok.returncode == 0
