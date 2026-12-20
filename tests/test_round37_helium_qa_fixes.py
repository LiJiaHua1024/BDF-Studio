from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import numpy as np
import pytest
import soundfile as sf
from fastapi.testclient import TestClient
from pydantic import ValidationError

from bdf_studio.core import audio_editing
from bdf_studio.core.models import (
    AudioClip,
    Project,
    RenderJob,
    RenderMode,
    Track,
    TrackType,
    WarpMarker,
)
from bdf_studio.core.project_store import ProjectStore
from bdf_studio.core.voice_library import VoiceLibrary
from bdf_studio.engines import acemusic_flash, acestep, acestep_worker, soulx_worker
from bdf_studio.server import app as server_app
from bdf_studio.server.render_service import RenderService, resolve_repaint_target

ROOT = Path(__file__).resolve().parent.parent


def _isolated_service(tmp_path: Path) -> tuple[ProjectStore, RenderService]:
    store = ProjectStore(tmp_path / "projects")
    render_root = tmp_path / "renders"
    render_root.mkdir(parents=True, exist_ok=True)
    rs = RenderService(store, render_root=render_root)
    return store, rs


def test_persist_jobs_preserves_dirty_ids_and_create_job_rolls_back(tmp_path: Path):
    store, rs = _isolated_service(tmp_path)
    project = store.create("Rollback")
    track = project.add_track(Track(name="Vocal", type=TrackType.VOCAL))
    store.save(project)

    # Force a write failure during _publish_job and confirm dirty IDs & jobs ledger rollback.
    with patch("bdf_studio.server.render_service.atomic_write_text", side_effect=OSError("disk full")):
        with pytest.raises(OSError, match="disk full"):
            rs.create_job(project.id, RenderMode.SVS_SCORE, track_id=track.id)
    assert len(rs.jobs) == 0

    # A subsequent valid job succeeds cleanly.
    valid = rs.create_job(project.id, RenderMode.SVS_SCORE, track_id=track.id)
    assert valid.id in rs.jobs

    # When _persist_jobs fails on an existing dirty job, _dirty_job_ids is preserved.
    rs._dirty_job_ids.add(valid.id)
    with patch("bdf_studio.server.render_service.atomic_write_text", side_effect=OSError("transient")):
        with pytest.raises(OSError, match="transient"):
            rs._persist_jobs()
    assert valid.id in rs._dirty_job_ids


def test_render_non_finite_timings_rejected_without_poisoning_ledger(tmp_path: Path):
    for bad in (float("nan"), float("inf"), float("-inf")):
        with pytest.raises(ValidationError, match="finite"):
            RenderJob(project_id="proj_1", mode=RenderMode.SVS_SCORE, start_s=bad)
        with pytest.raises(ValidationError, match="finite"):
            RenderJob(project_id="proj_1", mode=RenderMode.SVS_SCORE, clip_progress={"c1": bad})
        with pytest.raises(ValidationError, match="finite"):
            server_app.RenderRequest(start_s=bad)

    store, rs = _isolated_service(tmp_path)
    project = store.create("NonFiniteRender")
    track = project.add_track(Track(name="Audio", type=TrackType.AUDIO))
    clip = AudioClip(path=str(tmp_path / "a.wav"), start_ticks=0, duration_ticks=960)
    track.clips.append(clip)
    vocal_track = project.add_track(Track(name="Vocal", type=TrackType.VOCAL))
    store.save(project)

    with pytest.raises(ValueError, match="finite"):
        resolve_repaint_target(project, None, clip.id, float("nan"), 1.0)
    with pytest.raises(ValueError, match="finite"):
        rs.create_job(project.id, RenderMode.SVS_SCORE, track_id=vocal_track.id, start_s=float("nan"))
    with pytest.raises(ValueError, match="finite"):
        rs.create_job(project.id, RenderMode.INSTRUMENT_LAYER, clip_id=clip.id, start_s=float("nan"), end_s=1.0, music_track="drums", caption="x")
    with pytest.raises(ValueError, match="finite"):
        rs.create_job(project.id, RenderMode.MUSIC_ENHANCE, source_audio=str(tmp_path / "a.wav"), start_s=float("nan"), end_s=1.0, caption="x")
    assert len(rs.jobs) == 0

    with (
        patch.object(server_app, "store", store),
        patch.object(server_app, "render_service", rs),
    ):
        client = TestClient(server_app.app)
        resp = client.post(
            f"/api/projects/{project.id}/render/repaint",
            content=f'{{"clip_id":"{clip.id}","start_s":NaN,"end_s":NaN,"caption":"test"}}',
            headers={"content-type": "application/json"},
        )
        assert resp.status_code == 422, resp.text
        resp_layer = client.post(
            f"/api/projects/{project.id}/render/instrument-layer",
            content=f'{{"clip_id":"{clip.id}","start_s":NaN,"end_s":NaN,"music_track":"drums","caption":"test"}}',
            headers={"content-type": "application/json"},
        )
        assert resp_layer.status_code == 422, resp_layer.text
        assert len(rs.jobs) == 0


def test_slide_clip_warp_rejects_non_finite_and_retarget_rolls_back_all_clips(tmp_path: Path):
    project = Project(title="WarpMultiRollback", bpm=120.0)
    track = project.add_track(Track(name="Audio", type=TrackType.AUDIO))
    c1 = AudioClip(
        path=str(tmp_path / "c1.wav"),
        start_ticks=0,
        duration_ticks=960,
        warp_active=True,
        warp_slide_seconds=0.1,
        warp_slide_ticks=96.0,
        warp_markers=[WarpMarker(source_seconds=0.0, target_seconds=0.0), WarpMarker(source_seconds=1.0, target_seconds=1.0)],
    )
    c2 = AudioClip(
        path=str(tmp_path / "c2.wav"),
        start_ticks=960,
        duration_ticks=960,
        warp_active=True,
        warp_slide_seconds=0.2,
        warp_slide_ticks=192.0,
        warp_markers=[WarpMarker(source_seconds=0.0, target_seconds=0.0), WarpMarker(source_seconds=1.0, target_seconds=1.0)],
    )
    track.clips.extend([c1, c2])

    with patch.object(audio_editing, "_unwarped_input", return_value=(None, 48000, 0, 1.0, 0)):
        for bad in (float("nan"), float("inf"), float("-inf")):
            with pytest.raises(ValueError, match="finite"):
                audio_editing.slide_clip_warp(project, c1, bad, tmp_path)

    old_project = project.model_copy(deep=True)
    project.bpm = 60.0
    project.tempo_map[0].bpm = 60.0
    orphan_wav = tmp_path / "orphan_c1_warp.wav"
    calls = {"n": 0}

    def fake_update(proj, clip, markers, uploads_dir, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            orphan_wav.write_bytes(b"fake")
            clip.path = str(orphan_wav)
            return clip, orphan_wav
        raise ValueError("clip2 boom")

    with (
        patch.object(audio_editing, "_warp_input_seconds", return_value=1.0),
        patch.object(audio_editing, "update_clip_warp_markers", side_effect=fake_update),
    ):
        with pytest.raises(ValueError, match="clip2 boom"):
            audio_editing.retarget_warp_markers_for_tempo_change(old_project, project, tmp_path)

    assert c1.path == str(tmp_path / "c1.wav")
    assert c1.warp_slide_seconds == pytest.approx(0.1)
    assert c2.warp_slide_seconds == pytest.approx(0.2)
    assert not orphan_wav.exists()


def test_voice_library_trim_rejects_non_finite_before_reading(tmp_path: Path):
    vl = VoiceLibrary(tmp_path / "voices")
    with patch("bdf_studio.core.voice_library.sf.read") as mock_read:
        for bad_s, bad_e in ((float("nan"), 1.0), (0.0, float("inf"))):
            with pytest.raises(ValueError, match="finite"):
                vl.create_trimmed_copy("voice_missing", bad_s, bad_e)
        mock_read.assert_not_called()


def test_workers_kill_subprocess_on_keyboard_interrupt(tmp_path: Path):
    for mod, cls_name in ((acestep_worker, "AceStepWorkerManager"), (soulx_worker, "SoulXWorkerManager")):
        mgr = getattr(mod, cls_name)(tmp_path)
        fake_proc = MagicMock()
        fake_proc.poll.return_value = None
        fake_proc.stdin = MagicMock()
        fake_proc.stdout = MagicMock()
        fake_proc.stdout.readline.return_value = ""
        mgr._process = fake_proc
        with (
            patch.object(mgr, "_spawn_locked", return_value=fake_proc),
            patch.object(mgr, "_kill_for_cancellation") as mock_kill,
            patch.object(mod.queue.Queue, "get", side_effect=KeyboardInterrupt("ctrl-c")),
        ):
            with pytest.raises(KeyboardInterrupt):
                mgr.request({"op": "render"}, timeout_s=5.0)
            mock_kill.assert_called_once_with(fake_proc)


def test_acestep_strips_verbatim_config_overrides_and_audio_paths(tmp_path: Path):
    repo = tmp_path / "repo"
    (repo / "checkpoints").mkdir(parents=True)
    src = tmp_path / "in.wav"
    sf.write(str(src), np.zeros(1600, dtype=np.float32), 16000)
    engine = acestep.ACEStepEngine(repo_path=repo, device="cpu", warm_worker=False)
    captured: dict[str, object] = {}

    def fake_strip(value: object) -> str:
        return str(value).removeprefix("\\\\?\\")

    def fake_run_cancellable(cmd, cancellation, **kwargs):
        cfg_idx = cmd.index("--config") + 1
        captured["cfg"] = json.loads(Path(cmd[cfg_idx]).read_text(encoding="utf-8"))
        return SimpleNamespace(returncode=1, stdout="stop")

    with (
        patch("bdf_studio.engines.acestep.strip_windows_verbatim_prefix", side_effect=fake_strip),
        patch.object(engine, "_require"),
        patch.object(engine, "_acquire_vram") as mock_vram,
        patch("bdf_studio.engines.acestep.run_cancellable", side_effect=fake_run_cancellable),
    ):
        mock_vram.return_value.__enter__ = lambda self: None
        mock_vram.return_value.__exit__ = lambda self, *a: False
        with pytest.raises(Exception, match="ACE-Step generation failed"):
            engine._run_generation(
                {
                    "task_type": "cover",
                    "project_root": "\\\\?\\" + str(repo),
                    "save_dir": "\\\\?\\" + str(tmp_path / "out"),
                    "src_audio": str(src),
                },
                tmp_path / "final.wav",
            )

    cfg = captured["cfg"]
    assert isinstance(cfg, dict)
    for k in ("project_root", "checkpoint_dir", "save_dir", "src_audio"):
        assert not str(cfg[k]).startswith("\\\\?\\")


def test_atomic_wav_rewrites_preserve_original_on_write_error(tmp_path: Path):
    sr = 16000
    orig_data = np.full((sr, 1), 0.25, dtype=np.float32)
    wav = tmp_path / "sample.wav"
    sf.write(str(wav), orig_data, sr, subtype="PCM_24")
    before = wav.read_bytes()

    with patch("bdf_studio.engines.acemusic_flash.sf.write", side_effect=OSError("boom")):
        with pytest.raises(OSError, match="boom"):
            acemusic_flash.fit_wav_to_duration(wav, 0.5)
    assert wav.read_bytes() == before

    with patch("bdf_studio.engines.acestep.sf.write", side_effect=OSError("boom")):
        with pytest.raises(OSError, match="boom"):
            acestep.fit_audio_duration(wav, 0.5)
    assert wav.read_bytes() == before
    assert not list(tmp_path.glob("*.tmp.wav"))


def test_tauri_sidecar_exit_sets_allow_main_close_and_bumps_generation():
    lib_rs = (ROOT / "src-tauri/src/lib.rs").read_text(encoding="utf-8")
    assert "exit_shared.allow_main_close.store(true, Ordering::SeqCst);" in lib_rs
    assert "*gen_guard = gen_guard.wrapping_add(1);" in lib_rs
    assert "if shared.allow_main_close.load(Ordering::SeqCst)" in lib_rs
    assert "*g == generation && !shared.allow_main_close.load(Ordering::SeqCst)" in lib_rs
