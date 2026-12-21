from __future__ import annotations

import asyncio
import gc
import io
import json
import os
import signal
import subprocess
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import MagicMock, patch

import numpy as np
import pytest
import soundfile as sf
from fastapi import UploadFile

from bdf_studio import mcp_server
from bdf_studio.core import diagnostics, sound_pool
from bdf_studio.core.diffsinger_library import DiffSingerLibrary
from bdf_studio.core.models import (
    Note,
    RenderJob,
    RenderJobStatus,
    RenderMode,
    Track,
    TrackType,
)
from bdf_studio.core.platform_utils import atomic_copy_file
from bdf_studio.core.project_store import ProjectStore
from bdf_studio.core.voice_library import VoiceLibrary
from bdf_studio.engines import (
    acestep_worker,
    processes,
    soulx_worker,
)
from bdf_studio.engines import (
    diffsinger as ds_mod,
)
from bdf_studio.engines.vram import VRAMManager
from bdf_studio.server import app as server_app
from bdf_studio.server.render_service import (
    RenderService,
    _fold_loop_ready_crossfade,
    postprocess_generated_sound,
)

ROOT = Path(__file__).resolve().parent.parent


def _isolated_service(tmp_path: Path) -> tuple[ProjectStore, RenderService]:
    store = ProjectStore(tmp_path / "projects")
    render_root = tmp_path / "renders"
    render_root.mkdir(parents=True, exist_ok=True)
    return store, RenderService(store, render_root=render_root)


def test_diffsinger_vram_weakref_hook_and_shutdown(tmp_path: Path):
    lib = DiffSingerLibrary(data_dir=tmp_path / "data", voicebanks_dir=tmp_path / "vbs")
    vram = VRAMManager()
    eng1 = ds_mod.DiffSingerEngine(lib, vram=vram, force_cpu=True)
    eng2 = ds_mod.DiffSingerEngine(lib, vram=vram, force_cpu=True)
    assert eng1._vram_owner_id != eng2._vram_owner_id
    assert len(vram._eviction_hooks.get("diffsinger", [])) == 2

    eng1.shutdown()
    assert len(vram._eviction_hooks.get("diffsinger", [])) == 1

    del eng2
    gc.collect()
    vram.evict_other_engines(keep_family="other")
    assert not vram._eviction_hooks.get("diffsinger")


def test_diffsinger_get_session_evicts_outside_lock_and_acquires_vram(tmp_path: Path, monkeypatch):
    lib = DiffSingerLibrary(data_dir=tmp_path / "data", voicebanks_dir=tmp_path / "vbs")
    vram = VRAMManager()
    eng = ds_mod.DiffSingerEngine(lib, vram=vram)
    fake_model = tmp_path / "model.onnx"
    fake_model.write_bytes(b"onnx")

    lock_held_during_evict: list[bool] = []

    def _spy_evict(**kwargs):
        acquired = eng._lock.acquire(blocking=False)
        if acquired:
            eng._lock.release()
        # Because _lock is an RLock, same-thread acquire always succeeds;
        # instead verify via _is_owned helper isn't needed — check source contract below.
        lock_held_during_evict.append(kwargs.get("keep_owner") == eng._vram_owner_id)
        return []

    monkeypatch.setattr(eng, "_providers", lambda: ("CUDAExecutionProvider", "CPUExecutionProvider"))
    monkeypatch.setattr(vram, "evict_other_engines", _spy_evict)
    monkeypatch.setattr(ds_mod.ort, "InferenceSession", lambda *a, **kw: MagicMock(get_providers=lambda: ["CPUExecutionProvider"]))
    eng._get_session(fake_model)
    assert lock_held_during_evict == [True]

    # Verify _evict call is placed before `with self._lock:` in _get_session
    import inspect
    src = inspect.getsource(ds_mod.DiffSingerEngine._get_session)
    assert src.index("evict_other_engines") < src.index("with self._lock:\n            existing = self._sessions.get(cache_key)\n            existing_req")

    # Verify _acquire_vram actually enters vram.acquire on GPU provider
    entered: list[str] = []
    from contextlib import contextmanager

    @contextmanager
    def _fake_acquire(engine_name, est, **kwargs):
        entered.append(engine_name)
        yield MagicMock()

    monkeypatch.setattr(vram, "acquire", _fake_acquire)
    with eng._acquire_vram():
        assert eng._vram_local.depth == 1
        with eng._acquire_vram():
            assert eng._vram_local.depth == 2
    assert eng._vram_local.depth == 0
    assert entered == ["diffsinger"]
    eng.shutdown()


def test_tauri_supervisor_drops_child_lock_before_navigate_and_destroy():
    lib_rs = (ROOT / "src-tauri/src/lib.rs").read_text(encoding="utf-8")
    idx_exit = lib_rs.index("let exited_status = {")
    idx_take = lib_rs.index("let _ = guard.take();", idx_exit)
    idx_tail = lib_rs.index("if let Some(exit_status) = exited_status {", idx_take)
    idx_nav = lib_rs.index("main_win.navigate(recovery_url)", idx_tail)
    idx_logs = lib_rs.index("shared\n                    .logs", idx_tail)
    assert idx_exit < idx_take < idx_tail < idx_logs < idx_nav


def test_run_cancellable_reraises_communicate_exception_after_exit():
    fake_proc = MagicMock()
    fake_proc.pid = 999999
    fake_proc.returncode = 0
    fake_proc.poll.return_value = 0
    fake_proc.communicate.side_effect = UnicodeDecodeError("utf-8", b"\xff", 0, 1, "bad byte")

    with (
        patch("bdf_studio.engines.processes.subprocess.Popen", return_value=fake_proc),
        patch("bdf_studio.engines.processes.terminate_process_tree") as mock_terminate,
    ):
        with pytest.raises(UnicodeDecodeError):
            processes.run_cancellable(["dummy"], None, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        mock_terminate.assert_called_once_with(fake_proc)


def test_terminate_process_tree_never_kills_invalid_or_protected_pgids(monkeypatch):
    monkeypatch.setattr(processes, "is_windows", lambda: False)
    mock_killpg = MagicMock()
    sigkill = getattr(signal, "SIGKILL", 9)
    if not hasattr(signal, "SIGKILL"):
        monkeypatch.setattr(signal, "SIGKILL", sigkill, raising=False)
    monkeypatch.setattr(os, "killpg", mock_killpg, raising=False)

    if hasattr(os, "getpgrp"):
        own_pgid = os.getpgrp()
    else:
        own_pgid = 4242
        monkeypatch.setattr(os, "getpgrp", lambda: own_pgid, raising=False)

    real_getpgid = getattr(os, "getpgid", None)
    parent_pid = os.getppid()
    parent_pgid = None
    if real_getpgid is not None and parent_pid > 1:
        try:
            parent_pgid = real_getpgid(parent_pid)
        except OSError:
            parent_pgid = None
    elif real_getpgid is None and parent_pid > 1:
        parent_pgid = 5353

        def real_getpgid(p):
            return parent_pgid if p == parent_pid else p

        monkeypatch.setattr(os, "getpgid", real_getpgid, raising=False)

    dangerous_pids = [MagicMock(), 1, 0, -1, True, False, None, "1", own_pgid]
    for poll_val in (0, None):
        for bad_pid in dangerous_pids:
            fake = MagicMock()
            fake.pid = bad_pid
            fake.poll.return_value = poll_val
            processes.terminate_process_tree(fake)

    protected_pgids = [1, 0, -1, own_pgid]
    if parent_pgid is not None:
        protected_pgids.append(parent_pgid)
    for poll_val in (0, None):
        for bad_pgid in protected_pgids:
            fake = MagicMock()
            fake.pid = 999999
            fake.poll.return_value = poll_val
            with patch.object(os, "getpgid", side_effect=lambda p, target=bad_pgid: target if p == 999999 else real_getpgid(p)):
                processes.terminate_process_tree(fake)

    assert processes._valid_kill_pgid(MagicMock()) is None
    assert processes._valid_kill_pgid(1) is None
    assert processes._valid_kill_pgid(0) is None
    assert processes._valid_kill_pgid(-1) is None
    assert processes._valid_kill_pgid(True) is None
    assert processes._valid_kill_pgid(own_pgid) is None
    processes._killpg_quiet(1, sigkill)
    assert processes._killpg_checked(1, sigkill) is False
    mock_killpg.assert_not_called()


def test_atomic_copy_file_preserves_destination_on_error(tmp_path: Path):
    src = tmp_path / "src.wav"
    dst = tmp_path / "dst.wav"
    src.write_bytes(b"new-audio")
    dst.write_bytes(b"old-audio")

    with patch("bdf_studio.core.platform_utils.shutil.copyfile", side_effect=OSError("disk full")):
        with pytest.raises(OSError, match="disk full"):
            atomic_copy_file(src, dst)
    assert dst.read_bytes() == b"old-audio"
    assert list(tmp_path.glob("*.tmp*")) == []

    atomic_copy_file(src, dst)
    assert dst.read_bytes() == b"new-audio"
    assert list(tmp_path.glob("*.tmp*")) == []


def test_workers_close_dead_process_pipes_before_respawn(tmp_path: Path):
    for mod, cls_name in ((acestep_worker, "AceStepWorkerManager"), (soulx_worker, "SoulXWorkerManager")):
        mgr = getattr(mod, cls_name)(tmp_path)
        dead_proc = MagicMock()
        dead_proc.poll.return_value = 1
        fresh_proc = MagicMock()
        fresh_proc.poll.return_value = None
        mgr._proc = dead_proc
        with (
            patch.object(mgr, "_close_process_pipes") as mock_close,
            patch.object(mgr, "_spawn_locked", return_value=fresh_proc) as mock_spawn,
        ):
            assert mgr._ensure_process() is fresh_proc
            mock_close.assert_called_once_with(dead_proc)
            mock_spawn.assert_called_once()


def test_start_bat_no_delayed_expansion_and_web_open_browser():
    raw = (ROOT / "start.bat").read_bytes()
    assert b"\r\n" in raw
    lf_only = raw.count(b"\n") - raw.count(b"\r\n")
    assert lf_only == 0
    txt = raw.decode("utf-8")
    assert "enabledelayedexpansion" not in txt.lower()
    assert 'if "%BDF_STUDIO_WEB_FLAG%"=="1" (' in txt
    assert 'if "%BDF_STUDIO_OPEN_BROWSER_FLAG%"=="0" set "BDF_STUDIO_HEADLESS_WEB=1"' in txt
    assert 'if "%BDF_STUDIO_HEADLESS_WEB%"=="1" (' in txt


def test_mcp_cancel_render_job_timeout_and_atomic_offline_cancel(tmp_path: Path, monkeypatch):
    store, rs = _isolated_service(tmp_path)
    project = store.create("McpCancelW39")
    running = RenderJob(project_id=project.id, mode=RenderMode.SVS_SCORE, status=RenderJobStatus.RUNNING)
    queued = RenderJob(project_id=project.id, mode=RenderMode.SVS_SCORE, status=RenderJobStatus.QUEUED)
    rs.jobs[running.id] = running
    rs.jobs[queued.id] = queued
    rs._persist_jobs()

    monkeypatch.setattr(mcp_server, "store", store)
    monkeypatch.setattr(mcp_server, "render_service", rs)
    monkeypatch.setattr(mcp_server, "loopback_server_base_url", lambda: "http://127.0.0.1:8765")

    def _timeout(_req, timeout=1.0):
        raise urllib.error.URLError(TimeoutError("timed out"))

    monkeypatch.setattr(urllib.request, "urlopen", _timeout)
    with pytest.raises(RuntimeError, match="timed out contacting live BDF Studio server"):
        mcp_server.cancel_render_job(queued.id)

    def _refused(_req, timeout=1.0):
        raise urllib.error.URLError(ConnectionRefusedError("refused"))

    monkeypatch.setattr(urllib.request, "urlopen", _refused)
    with pytest.raises(RuntimeError, match="owned by another live process"):
        mcp_server.cancel_render_job(running.id)

    cancelled = json.loads(mcp_server.cancel_render_job(queued.id))
    assert cancelled["status"] == "canceled"


def test_render_service_predicted_f0_traversal_and_nan_guards(tmp_path: Path):
    store, rs = _isolated_service(tmp_path)
    project = store.create("PredF0Safe")
    evil_track_id = "x/../../../escaped"
    track = project.add_track(Track(id=evil_track_id, name="Evil", type=TrackType.VOCAL))
    track.add_note(Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="la"))
    store.save(project)

    safe_path = rs._predicted_f0_path(project.id, evil_track_id)
    assert safe_path.is_relative_to(rs._project_dir(project.id))
    assert ".." not in safe_path.name

    with patch.object(
        rs.diffsinger_engine,
        "predict_pitch_and_duration",
        return_value={
            "voicebank_id": "vb",
            "times": [0.0, 0.1, float("nan")],
            "f0_hz": [220.0, float("inf"), 220.0],
            "pitch_midi": [57.0, 57.0, 57.0],
            "phoneme_timings": [],
        },
    ):
        res = rs.predict_vocal_ai_pitch(project.id, evil_track_id)
    assert res["times"] == [0.0]
    assert not (tmp_path / "escaped.json").exists()
    persisted = json.loads(Path(res["path"]).read_text(encoding="utf-8"))
    assert persisted["times"] == [0.0]


def test_temp_cleanup_and_sound_pool_rollback(tmp_path: Path):
    sr = 16000
    wav = tmp_path / "sound.wav"
    sf.write(str(wav), np.full((sr, 1), 0.2, dtype=np.float32), sr, subtype="PCM_24")

    with patch("bdf_studio.server.render_service.subprocess.run", side_effect=OSError("ffmpeg missing")):
        with pytest.raises(OSError, match="ffmpeg missing"):
            postprocess_generated_sound(wav, 1.0, 0.0, 1.0)
    assert not list(tmp_path.glob("*.postprocess.wav"))

    with patch("bdf_studio.server.render_service.sf.write", side_effect=OSError("disk full")):
        with pytest.raises(OSError, match="disk full"):
            _fold_loop_ready_crossfade(wav, 0.5, 20.0)
    assert not list(tmp_path.glob("*.loopfold.wav"))

    # sound_pool.record_pool_entry cleans copied WAV on save_pool_index error
    with patch("bdf_studio.core.sound_pool.save_pool_index", side_effect=OSError("index boom")):
        with pytest.raises(OSError, match="index boom"):
            sound_pool.record_pool_entry(tmp_path, "proj_1", wav, {"prompt": "test"})
    assert list(sound_pool.pool_root(tmp_path, "proj_1").glob("*.wav")) == []


def test_upload_and_voice_library_and_diagnostics_guards(tmp_path: Path):
    async def run_upload_cancel():
        dest = tmp_path / "up.bin"
        upload = UploadFile(filename="a.wav", file=io.BytesIO(b"abc"))
        with patch.object(upload, "read", side_effect=asyncio.CancelledError()):
            with pytest.raises(asyncio.CancelledError):
                await server_app._stream_upload_to_path(upload, dest, 1024)
        assert not dest.exists()

    asyncio.run(run_upload_cancel())

    # VoiceLibrary.create & create_trimmed_copy unlink destination on _save error
    vl = VoiceLibrary(tmp_path / "voices")
    src = tmp_path / "voice.wav"
    sf.write(str(src), np.full((16000, 1), 0.2, dtype=np.float32), 16000, subtype="PCM_24")
    with patch.object(vl, "_save", side_effect=OSError("save boom")):
        with pytest.raises(OSError, match="save boom"):
            vl.create("test.wav", io.BytesIO(src.read_bytes()))
    assert list((tmp_path / "voices").glob("voice_*.wav")) == []

    # diagnostics.write_acoustic_metrics rejects NaN and writes atomically
    metrics_path = tmp_path / "metrics.json"
    metrics_path.write_text('{"ok":true}', encoding="utf-8")
    with pytest.raises(ValueError):
        diagnostics.write_acoustic_metrics(metrics_path, {"bad": float("nan")})
    assert metrics_path.read_text(encoding="utf-8") == '{"ok":true}'
