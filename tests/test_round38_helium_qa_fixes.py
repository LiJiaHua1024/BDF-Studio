from __future__ import annotations

import asyncio
import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import numpy as np
import pytest
import soundfile as sf

from bdf_studio.core import audio_editing
from bdf_studio.core.models import (
    AudioClip,
    Project,
    Track,
    TrackType,
    WarpMarker,
)
from bdf_studio.core.project_store import ProjectStore
from bdf_studio.engines import acestep_worker, soulx, soulx_worker
from bdf_studio.engines import speech as speech_mod
from bdf_studio.server import app as server_app
from bdf_studio.server.events import EventBus
from bdf_studio.server.render_service import RenderService


def _isolated_service(tmp_path: Path) -> tuple[ProjectStore, RenderService]:
    store = ProjectStore(tmp_path / "projects")
    render_root = tmp_path / "renders"
    render_root.mkdir(parents=True, exist_ok=True)
    rs = RenderService(store, render_root=render_root)
    return store, rs


def test_create_add_layer_candidate_jobs_rolls_back_created_jobs_and_disk(tmp_path: Path):
    store, rs = _isolated_service(tmp_path)
    project = store.create("AddLayerRollback")
    track = project.add_track(Track(name="Audio", type=TrackType.AUDIO))
    src = tmp_path / "src.wav"
    sf.write(str(src), np.full((16000, 1), 0.1, dtype=np.float32), 16000, subtype="PCM_24")
    track.clips.append(AudioClip(path=str(src), start_ticks=0, duration_ticks=960))
    store.save(project)

    real_create = rs.create_job
    calls = {"n": 0}
    created_ids: list[str] = []

    def fail_on_second(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 2:
            raise RuntimeError("candidate 2 boom")
        job = real_create(*args, **kwargs)
        created_ids.append(job.id)
        return job

    def fake_render_range(proj, out_path: Path, start_ticks: int, end_ticks: int):
        out_path.parent.mkdir(parents=True, exist_ok=True)
        sf.write(str(out_path), np.full((16000, 1), 0.1, dtype=np.float32), 16000, subtype="PCM_24")

    with (
        patch("bdf_studio.server.render_service.render_master_range_input", side_effect=fake_render_range),
        patch.object(rs, "create_job", side_effect=fail_on_second),
    ):
        with pytest.raises(RuntimeError, match="candidate 2 boom"):
            rs.create_add_layer_candidate_jobs(
                project.id,
                "guitar",
                "warm acoustic guitar",
                0.0,
                1.0,
                candidate_count=2,
                use_full_project_context=False,
            )

    assert len(created_ids) == 1
    assert created_ids[0] not in rs.jobs
    assert created_ids[0] not in rs._dirty_job_ids
    persisted = json.loads(rs.jobs_path.read_text(encoding="utf-8")) if rs.jobs_path.exists() else []
    assert all(item["id"] != created_ids[0] for item in persisted)
    ctx_files = list((rs._project_dir(project.id) / "add_layer_inputs").glob("*.wav"))
    assert ctx_files == []


def test_retarget_warp_markers_restores_track_render_path_on_failure(tmp_path: Path):
    project = Project(title="WarpRenderPathRollback", bpm=120.0)
    track = project.add_track(Track(name="Audio", type=TrackType.AUDIO, render_path=str(tmp_path / "c1.wav")))
    c1 = AudioClip(
        path=str(tmp_path / "c1.wav"),
        start_ticks=0,
        duration_ticks=960,
        warp_active=True,
        warp_markers=[WarpMarker(source_seconds=0.0, target_seconds=0.0), WarpMarker(source_seconds=1.0, target_seconds=1.0)],
    )
    c2 = AudioClip(
        path=str(tmp_path / "c2.wav"),
        start_ticks=960,
        duration_ticks=960,
        warp_active=True,
        warp_markers=[WarpMarker(source_seconds=0.0, target_seconds=0.0), WarpMarker(source_seconds=1.0, target_seconds=1.0)],
    )
    track.clips.extend([c1, c2])
    old_project = project.model_copy(deep=True)
    project.bpm = 60.0
    project.tempo_map[0].bpm = 60.0
    orphan_wav = tmp_path / "c1_warp.wav"
    calls = {"n": 0}

    def fake_update(proj, clip, markers, uploads_dir, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            orphan_wav.write_bytes(b"fake")
            old_path = clip.path
            clip.path = str(orphan_wav)
            audio_editing._clear_clip_owner_render_path(proj, clip, old_path)
            return clip, orphan_wav
        raise ValueError("clip2 boom")

    with (
        patch.object(audio_editing, "_warp_input_seconds", return_value=1.0),
        patch.object(audio_editing, "update_clip_warp_markers", side_effect=fake_update),
    ):
        with pytest.raises(ValueError, match="clip2 boom"):
            audio_editing.retarget_warp_markers_for_tempo_change(old_project, project, tmp_path)

    assert track.render_path == str(tmp_path / "c1.wav")
    assert c1.path == str(tmp_path / "c1.wav")
    assert not orphan_wav.exists()


def test_update_clip_warp_markers_cleans_wav_and_restores_state_on_post_write_error(tmp_path: Path):
    sr = 16000
    src = tmp_path / "src.wav"
    sf.write(str(src), np.full((sr, 1), 0.25, dtype=np.float32), sr, subtype="PCM_24")
    project = Project(title="WarpPostWriteError", bpm=120.0)
    track = project.add_track(Track(name="Audio", type=TrackType.AUDIO, render_path=str(src)))
    clip = AudioClip(path=str(src), start_ticks=0, duration_ticks=960)
    track.clips.append(clip)

    uploads_dir = tmp_path / "uploads"
    markers = [
        WarpMarker(source_seconds=0.0, target_seconds=0.0),
        WarpMarker(source_seconds=0.5, target_seconds=0.6),
        WarpMarker(source_seconds=1.0, target_seconds=1.0),
    ]

    with (
        patch.object(
            audio_editing,
            "_render_piecewise_warp",
            return_value=np.full((sr, 1), 0.25, dtype=np.float32),
        ),
        patch.object(
            audio_editing,
            "_project_snapshot_metadata_through_warp",
            side_effect=RuntimeError("metadata boom"),
        ),
    ):
        with pytest.raises(RuntimeError, match="metadata boom"):
            audio_editing.update_clip_warp_markers(project, clip, markers, uploads_dir)

    assert clip.path == str(src)
    assert clip.warp_active is False
    assert track.render_path == str(src)
    assert list(uploads_dir.glob("*_warp.wav")) == []


def test_sse_events_does_not_leak_subscriber_and_rejects_nan():
    bus = EventBus()

    async def run():
        with patch.object(server_app, "event_bus", bus):
            response = await server_app.events()
            # Calling events() without iterating must not register a leaked subscriber.
            assert len(bus._subscribers) == 0

            gen = response.body_iterator
            first = await gen.__anext__()
            assert "event: hello" in first
            assert len(bus._subscribers) == 1

            bus.publish("test_nan", {"value": float("nan")})
            with pytest.raises(ValueError):
                await gen.__anext__()
            assert len(bus._subscribers) == 0

    asyncio.run(run())


def test_apply_true_peak_ceiling_writes_atomically(tmp_path: Path):
    sr = 16000
    wav = tmp_path / "loud.wav"
    sf.write(str(wav), np.full((sr, 1), 0.99, dtype=np.float32), sr, subtype="PCM_24")
    before = wav.read_bytes()

    with patch("bdf_studio.engines.speech.sf.write", side_effect=OSError("disk full")):
        with pytest.raises(OSError, match="disk full"):
            speech_mod.apply_true_peak_ceiling(wav, ceiling_dbtp=-3.0)
    assert wav.read_bytes() == before
    assert list(tmp_path.glob("*.tmp*")) == []

    speech_mod.apply_true_peak_ceiling(wav, ceiling_dbtp=-3.0)
    assert wav.read_bytes() != before
    assert list(tmp_path.glob("*.tmp*")) == []


def test_workers_kill_subprocess_on_stdin_keyboard_interrupt(tmp_path: Path):
    for mod, cls_name in ((acestep_worker, "AceStepWorkerManager"), (soulx_worker, "SoulXWorkerManager")):
        mgr = getattr(mod, cls_name)(tmp_path)
        fake_proc = MagicMock()
        fake_proc.poll.return_value = None
        fake_proc.stdin = MagicMock()
        fake_proc.stdin.write.side_effect = KeyboardInterrupt("ctrl-c during write")
        fake_proc.stdout = MagicMock()
        mgr._process = fake_proc
        with (
            patch.object(mgr, "_spawn_locked", return_value=fake_proc),
            patch.object(mgr, "_kill_for_cancellation") as mock_kill,
        ):
            with pytest.raises(KeyboardInterrupt):
                mgr.request({"op": "render"}, timeout_s=5.0)
            mock_kill.assert_called_once_with(fake_proc)


def test_soulx_preroll_validation_and_atomic_write(tmp_path: Path):
    sr = 16000
    generated = tmp_path / "generated.wav"
    out = tmp_path / "out.wav"
    sf.write(str(generated), np.full((sr, 1), 0.2, dtype=np.float32), sr, subtype="PCM_24")
    sf.write(str(out), np.full((sr // 2, 1), 0.5, dtype=np.float32), sr, subtype="PCM_24")
    before = out.read_bytes()

    for bad in (float("nan"), float("inf"), float("-inf"), -0.1):
        with pytest.raises(ValueError, match="preroll_s"):
            soulx._trim_score_preroll(generated, out, preroll_s=bad)
        with pytest.raises(ValueError, match="keep_preroll_s"):
            soulx._trim_score_preroll(generated, out, keep_preroll_s=bad)

    engine = soulx.SoulXSingerEngine(repo_path=tmp_path)
    project = Project(title="SoulXPreroll")
    track = project.add_track(Track(name="Vocal", type=TrackType.VOCAL))
    for bad in (float("nan"), float("inf"), float("-inf"), -0.1):
        with pytest.raises(ValueError, match="keep_preroll_s"):
            engine.render_score(project, track, out, keep_preroll_s=bad)

    with patch("soundfile.write", side_effect=OSError("write boom")):
        with pytest.raises(OSError, match="write boom"):
            soulx._trim_score_preroll(generated, out, preroll_s=0.1, keep_preroll_s=0.0)
    assert out.read_bytes() == before
    assert list(tmp_path.glob("*.tmp*")) == []

    # Valid call replaces atomically
    soulx._trim_score_preroll(generated, out, preroll_s=0.1, keep_preroll_s=0.0)
    assert out.read_bytes() != before
    assert list(tmp_path.glob("*.tmp*")) == []
