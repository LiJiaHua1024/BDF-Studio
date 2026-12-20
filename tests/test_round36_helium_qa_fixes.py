from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from bdf_studio.core import audio_editing
from bdf_studio.core.models import (
    AudioClip,
    FrozenTrackState,
    Project,
    RenderJob,
    RenderMode,
    Track,
    TrackType,
    VocalClip,
    WarpMarker,
)
from bdf_studio.core.project_store import ProjectStore
from bdf_studio.engines import plugins
from bdf_studio.engines.acemusic_flash import AceMusicFlashClient, FlashRequestError
from bdf_studio.engines.acestep import ACEStepEngine
from bdf_studio.server import app as server_app
from bdf_studio.server.render_service import RenderService


def _isolated_client(tmp_path: Path):
    store = ProjectStore(tmp_path / "projects")
    render_root = tmp_path / "renders"
    render_root.mkdir(parents=True, exist_ok=True)
    rs = RenderService(store, render_root=render_root)
    return store, rs


def test_sound_loop_crossfade_ms_rejects_non_finite_and_negative(tmp_path: Path):
    for bad in (float("nan"), float("inf"), float("-inf"), -50.0):
        with pytest.raises(ValidationError, match="sound_loop_crossfade_ms"):
            RenderJob(
                project_id="proj_1",
                mode=RenderMode.SOUND_GENERATE,
                sound_loop_crossfade_ms=bad,
            )

    store, rs = _isolated_client(tmp_path)
    project = store.create("Crossfade")
    for bad in (float("nan"), float("inf"), -50.0):
        with pytest.raises(ValueError, match="sound_loop_crossfade_ms"):
            rs.create_job(
                project.id,
                RenderMode.SOUND_GENERATE,
                caption="whoosh",
                start_s=0.0,
                end_s=1.0,
                sound_loop_ready=False,
                sound_loop_crossfade_ms=bad,
            )

    # _persist_jobs must enforce allow_nan=False
    bad_job = RenderJob.model_construct(
        id="job_bad_nan",
        project_id=project.id,
        mode=RenderMode.SOUND_GENERATE,
        sound_loop_crossfade_ms=float("nan"),
        created_at=1.0,
    )
    rs.jobs[bad_job.id] = bad_job
    rs._dirty_job_ids.add(bad_job.id)
    with pytest.raises(ValueError, match="JSON compliant"):
        rs._persist_jobs()
    rs.jobs.pop(bad_job.id, None)
    rs._dirty_job_ids.discard(bad_job.id)

    with (
        patch.object(server_app, "store", store),
        patch.object(server_app, "render_service", rs),
    ):
        client = TestClient(server_app.app)
        for raw_val in ("NaN", "Infinity", "-50.0"):
            body = f'{{"start_s":0.0,"end_s":1.0,"sound_loop_ready":false,"sound_loop_crossfade_ms":{raw_val},"caption":"hi"}}'
            resp = client.post(
                f"/api/projects/{project.id}/render/sound-generate",
                content=body,
                headers={"content-type": "application/json"},
            )
            assert resp.status_code == 422, f"{raw_val}: {resp.status_code} {resp.text}"


def test_diffsinger_speaker_mix_rejected_on_create_track_and_model(tmp_path: Path):
    for bad in (float("nan"), float("inf"), float("-inf"), -1.0):
        with pytest.raises(ValidationError, match="diffsinger_speaker_mix"):
            Track(name="Vocal", diffsinger_speaker_mix={"spk": bad})
        with pytest.raises(ValidationError, match="diffsinger_speaker_mix"):
            server_app.CreateTrackRequest(name="Vocal", diffsinger_speaker_mix={"spk": bad})

    store, rs = _isolated_client(tmp_path)
    project = store.create("SpeakerMix")
    with (
        patch.object(server_app, "store", store),
        patch.object(server_app, "render_service", rs),
    ):
        client = TestClient(server_app.app)
        for raw_val in ("NaN", "Infinity", "-1.0"):
            body = f'{{"name":"Vocal","diffsinger_speaker_mix":{{"spk":{raw_val}}}}}'
            resp = client.post(
                f"/api/projects/{project.id}/tracks",
                content=body,
                headers={"content-type": "application/json"},
            )
            assert resp.status_code == 422, f"{raw_val}: {resp.status_code} {resp.text}"


def test_vocal_clip_preroll_and_frozen_at_reject_non_finite():
    with pytest.raises(ValidationError, match="render_preroll_seconds"):
        VocalClip(start_ticks=0, duration_ticks=480, render_preroll_seconds=float("inf"))
    with pytest.raises(ValidationError, match="frozen_at"):
        FrozenTrackState(
            audio_path="/tmp/a.wav",
            audio_clip_id="clip_1",
            duration_ticks=480,
            source_hash="a",
            context_hash="b",
            frozen_at=float("nan"),
        )
    with pytest.raises(ValidationError, match="frozen_at"):
        FrozenTrackState(
            audio_path="/tmp/a.wav",
            audio_clip_id="clip_1",
            duration_ticks=480,
            source_hash="a",
            context_hash="b",
            frozen_at=float("inf"),
        )


def test_sibling_warp_helpers_rollback_on_failure(tmp_path: Path):
    project = Project(title="WarpRollback")
    track = project.add_track(Track(name="Audio", type=TrackType.AUDIO))
    clip = AudioClip(
        path=str(tmp_path / "source.wav"),
        start_ticks=0,
        duration_ticks=960,
        warp_active=True,
        warp_mode="crisp",
        warp_slide_seconds=0.1,
        warp_slide_ticks=48,
        warp_markers=[
            WarpMarker(source_seconds=0.0, target_seconds=0.0),
            WarpMarker(source_seconds=0.5, target_seconds=0.6),
            WarpMarker(source_seconds=1.0, target_seconds=1.0),
        ],
    )
    track.clips.append(clip)

    with (
        patch.object(audio_editing, "_warp_input_seconds", return_value=1.0),
        patch.object(audio_editing, "update_clip_warp_markers", side_effect=RuntimeError("boom")),
    ):
        with pytest.raises(RuntimeError, match="boom"):
            audio_editing.set_clip_warp_mode(project, clip, "smooth", tmp_path)
        assert clip.warp_mode == "crisp"

        with pytest.raises(RuntimeError, match="boom"):
            audio_editing.reset_clip_warp_markers(project, clip, tmp_path)
        assert len(clip.warp_markers) == 3
        assert clip.warp_slide_seconds == pytest.approx(0.1)
        assert clip.warp_slide_ticks == 48

    old_project = project.model_copy(deep=True)
    with (
        patch.object(audio_editing, "_warp_input_seconds", return_value=1.0),
        patch.object(audio_editing, "update_clip_warp_markers", side_effect=RuntimeError("boom")),
    ):
        project.bpm = 150.0
        project.tempo_map[0].bpm = 150.0
        with pytest.raises(RuntimeError, match="boom"):
            audio_editing.retarget_warp_markers_for_tempo_change(old_project, project, tmp_path)
        assert clip.warp_slide_seconds == pytest.approx(0.1)
        assert clip.warp_slide_ticks == 48


def test_acestep_fallback_strips_windows_verbatim_prefix(tmp_path: Path):
    repo = tmp_path / "acestep_repo"
    (repo / "checkpoints").mkdir(parents=True)
    out = tmp_path / "out.wav"
    engine = ACEStepEngine(repo_path=repo, device="cpu", warm_worker=False)

    captured: dict[str, object] = {}

    def fake_strip(value: object) -> str:
        text = str(value)
        return text.removeprefix("\\\\?\\")

    def fake_run_cancellable(cmd, cancellation, **kwargs):
        captured["cmd"] = cmd
        captured["cwd"] = kwargs.get("cwd")
        captured["env"] = kwargs.get("env")
        cfg_idx = cmd.index("--config") + 1
        captured["cfg"] = json.loads(Path(cmd[cfg_idx]).read_text(encoding="utf-8"))
        return SimpleNamespace(returncode=1, stdout="stop")

    engine.repo = Path("\\\\?\\" + str(repo))
    with (
        patch("bdf_studio.engines.acestep.strip_windows_verbatim_prefix", side_effect=fake_strip),
        patch.object(engine, "_require"),
        patch.object(engine, "_acquire_vram") as mock_vram,
        patch("bdf_studio.engines.acestep.run_cancellable", side_effect=fake_run_cancellable),
    ):
        mock_vram.return_value.__enter__ = lambda self: None
        mock_vram.return_value.__exit__ = lambda self, *a: False
        with pytest.raises(Exception, match="ACE-Step generation failed"):
            engine._run_generation({"task_type": "text2music"}, out)

    cfg = captured["cfg"]
    assert isinstance(cfg, dict)
    for field in ("project_root", "checkpoint_dir", "save_dir"):
        assert not str(cfg[field]).startswith("\\\\?\\")
    assert not str(captured["cwd"]).startswith("\\\\?\\")
    env = captured["env"]
    assert isinstance(env, dict)
    assert not str(env["ACESTEP_CHECKPOINTS_DIR"]).startswith("\\\\?\\")
    assert "\\\\?\\" not in str(env["PYTHONPATH"])


def test_acemusic_flash_validates_timeouts():
    for bad in (float("nan"), float("inf"), float("-inf"), 0.0, -1.0):
        with pytest.raises(FlashRequestError, match="finite and positive"):
            AceMusicFlashClient(base_url="http://127.0.0.1:23765", timeout=bad)

    client = AceMusicFlashClient(base_url="http://127.0.0.1:23765", timeout=5.0)
    for bad in (float("nan"), float("inf"), 0.0, -2.0):
        with pytest.raises(FlashRequestError, match="finite and positive"):
            client._request_json("GET", "/api/info", timeout=bad)
        with pytest.raises(FlashRequestError, match="finite and positive"):
            client.shutdown_service(timeout_s=bad)


def test_plugins_worker_cleanup_on_base_exception_and_timeout_validation(tmp_path: Path):
    for bad in (float("nan"), float("inf"), 0.0, -1.0):
        with pytest.raises(ValueError, match="finite and positive"):
            plugins._run_inspection_worker([sys.executable, "-c", "pass"], bad)
        with pytest.raises(ValueError, match="finite and positive"):
            plugins._load_plugin_instance(MagicMock(), tmp_path / "a.vst3", bad)
        with pytest.raises(ValueError, match="finite and positive"):
            plugins.inspect_plugins_isolated(tmp_path / "a.vst3", timeout=bad)
        with pytest.raises(ValueError, match="finite and positive"):
            plugins._scan_plugin_directories_impl([tmp_path], max_total_seconds=bad)
        with pytest.raises(ValueError, match="finite and positive"):
            plugins._scan_plugin_directories_impl([tmp_path], timeout_per_plugin=bad)

    fake_stdin = MagicMock()
    fake_stdout = MagicMock()
    fake_stderr = MagicMock()
    fake_proc = MagicMock()
    fake_proc.stdin = fake_stdin
    fake_proc.stdout = fake_stdout
    fake_proc.stderr = fake_stderr
    fake_proc.communicate.side_effect = [RuntimeError("boom"), ("", "")]
    fake_proc.poll.return_value = None

    with (
        patch("bdf_studio.engines.plugins.subprocess.Popen", return_value=fake_proc),
        patch("bdf_studio.engines.processes.terminate_process_tree") as mock_kill,
    ):
        with pytest.raises(RuntimeError, match="boom"):
            plugins._run_inspection_worker([sys.executable, "-c", "pass"], 5.0)
        mock_kill.assert_called_once_with(fake_proc)
        fake_stdin.close.assert_called_once()
        fake_stdout.close.assert_called_once()
        fake_stderr.close.assert_called_once()
        fake_proc.wait.assert_called_once()
