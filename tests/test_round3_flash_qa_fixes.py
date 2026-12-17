from __future__ import annotations

import ast
import io
import json
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
import soundfile as sf
from fastapi.testclient import TestClient

from bdf_studio.core.audio_file_imports import probe_audio_file as real_probe_audio_file
from bdf_studio.core.models import Note, Project, Track, TrackType
from bdf_studio.core.project_store import ProjectStore
from bdf_studio.engines import soulx_worker as soulx_worker_engine
from bdf_studio.engines.base import EngineUnavailable
from bdf_studio.engines.soulx import SoulXSingerEngine
from bdf_studio.server import app as server_app
from bdf_studio.server.render_service import RenderService


class _DesktopManagerStub:
    def __init__(self):
        self.security_token = "secret-token"


def _setup_client(monkeypatch, tmp_path: Path) -> tuple[TestClient, ProjectStore, RenderService, dict[str, str]]:
    data = tmp_path / "data"
    projects_dir = data / "projects"
    renders_dir = data / "renders"
    uploads_dir = data / "uploads"
    for d in (projects_dir, renders_dir, uploads_dir):
        d.mkdir(parents=True, exist_ok=True)
    store = ProjectStore(projects_dir)
    service = RenderService(store, renders_dir)
    monkeypatch.setattr(server_app, "DATA", data)
    monkeypatch.setattr(server_app, "PROJECTS", projects_dir)
    monkeypatch.setattr(server_app, "RENDERS", renders_dir)
    monkeypatch.setattr(server_app, "UPLOADS", uploads_dir)
    monkeypatch.setattr(server_app, "store", store)
    monkeypatch.setattr(server_app, "render_service", service)
    monkeypatch.setattr(server_app, "_desktop_window_manager", _DesktopManagerStub())
    client = TestClient(server_app.app)
    return client, store, service, {"x-bdf-studio-desktop-token": "secret-token"}


def test_phoneme_timings_and_predicted_phonemes_enforce_validation_and_beat_anchor(monkeypatch, tmp_path: Path):
    client, store, service, _headers = _setup_client(monkeypatch, tmp_path)

    # 1. DiffSinger track still rejects forbidden placeholder 'la'
    ds_proj = Project(title="DS Validation", bpm=120, ppq=480)
    ds_track = ds_proj.add_track(Track(name="DS Lead", type=TrackType.VOCAL, language="ja", vocal_engine="diffsinger"))
    ds_note = Note(start_ticks=0, duration_ticks=480, pitch=64, lyric="さ")
    ds_track.add_note(ds_note)
    store.save(ds_proj)

    bad_ds = client.post(
        f"/api/projects/{ds_proj.id}/tracks/{ds_track.id}/notes/{ds_note.id}/phoneme-timings",
        json={"timings": [{"symbol": "la", "start_ms": 0.0, "duration_ms": 500.0, "is_vowel": True}]},
    )
    assert bad_ds.status_code == 422, bad_ds.text
    assert store.get(ds_proj.id).track(ds_track.id).notes[0].phonemes == []

    # 2. Default zh (non-flexible) vocal track rejects non-beat-anchored manual timings without corrupting edits
    zh_proj = Project(title="ZH Beat Anchor", bpm=120, ppq=480)
    zh_track = zh_proj.add_track(Track(name="Lead", type=TrackType.VOCAL, language="zh"))
    zh_note = Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="你")
    zh_track.add_note(zh_note)
    store.save(zh_proj)

    bad_anchor = client.post(
        f"/api/projects/{zh_proj.id}/tracks/{zh_track.id}/notes/{zh_note.id}/phoneme-timings",
        json={
            "timings": [
                {"symbol": "n", "start_ms": 0.0, "duration_ms": 60.0, "is_vowel": False},
                {"symbol": "i", "start_ms": 60.0, "duration_ms": 440.0, "is_vowel": True},
            ]
        },
    )
    assert bad_anchor.status_code == 422, bad_anchor.text
    followup_after_reject = client.post(
        f"/api/projects/{zh_proj.id}/tracks/{zh_track.id}/notes",
        json={"start_ticks": 480, "duration_ticks": 480, "pitch": 62, "lyric": "好"},
    )
    assert followup_after_reject.status_code == 200, followup_after_reject.text

    # 3. apply-predicted-phonemes on non-flexible track normalizes to contiguous beat-anchored timings
    monkeypatch.setattr(
        service,
        "predict_vocal_ai_pitch",
        lambda *_args, **_kwargs: {
            "phoneme_timings": [
                {"note_id": zh_note.id, "symbol": "n", "relative_start_ms": 0.0, "duration_ms": 60.0, "is_vowel": False},
                {"note_id": zh_note.id, "symbol": "i", "relative_start_ms": 60.0, "duration_ms": 440.0, "is_vowel": True},
            ]
        },
    )
    applied = client.post(
        f"/api/projects/{zh_proj.id}/tracks/{zh_track.id}/apply-predicted-phonemes",
        json={},
    )
    assert applied.status_code == 200, applied.text
    saved_note = next(n for n in store.get(zh_proj.id).track(zh_track.id).notes if n.id == zh_note.id)
    assert [(ph.symbol, ph.start_ms, ph.duration_ms) for ph in saved_note.phonemes] == [
        ("n", -60.0, 60.0),
        ("i", 0.0, 440.0),
    ]
    followup_after_apply = client.post(
        f"/api/projects/{zh_proj.id}/tracks/{zh_track.id}/notes",
        json={"start_ticks": 960, "duration_ticks": 480, "pitch": 64, "lyric": "啊"},
    )
    assert followup_after_apply.status_code == 200, followup_after_apply.text


def test_desktop_imports_acquire_project_mutation_lock_preventing_lost_updates(monkeypatch, tmp_path: Path):
    client, store, _service, headers = _setup_client(monkeypatch, tmp_path)
    proj = store.create("Locking Desktop Import")
    proj.add_track(Track(name="Lead Vocal", type=TrackType.VOCAL, language="zh"))
    store.save(proj)

    wav_src = tmp_path / "clip.wav"
    sf.write(str(wav_src), np.sin(np.linspace(0, 20, 2400, dtype=np.float32)) * 0.1, 24000)

    probe_started = threading.Event()
    allow_probe_finish = threading.Event()

    def _slow_probe(path: Path):
        probe_started.set()
        allow_probe_finish.wait(timeout=3.0)
        return real_probe_audio_file(path)

    monkeypatch.setattr(server_app, "probe_audio_file", _slow_probe)

    import_result: dict[str, int] = {}

    def _run_import():
        resp = client.post(
            "/api/desktop/import/audio-clip",
            json={"project_id": proj.id, "path": str(wav_src), "start_ticks": 0},
            headers=headers,
        )
        import_result["status"] = resp.status_code

    worker = threading.Thread(target=_run_import)
    worker.start()
    assert probe_started.wait(timeout=2.0)

    concurrent = client.post(
        f"/api/projects/{proj.id}/tracks",
        json={"name": "ConcurrentVocal", "type": "vocal", "language": "zh"},
    )
    assert concurrent.status_code == 200, concurrent.text
    allow_probe_finish.set()
    worker.join(timeout=5.0)
    assert import_result.get("status") == 200

    names = [track.name for track in store.get(proj.id).tracks]
    assert "ConcurrentVocal" in names
    assert "Audio — clip" in names

    # Structural assurance across all 4 existing-project desktop import endpoints
    app_src = Path(server_app.__file__).read_text(encoding="utf-8")
    tree = ast.parse(app_src)
    by_name = {node.name: node for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))}
    for fn_name in (
        "desktop_import_audio_clip",
        "desktop_import_audio_files",
        "desktop_import_midi_clips",
        "desktop_import_video",
    ):
        fn = by_name[fn_name]
        lock_calls = [
            call
            for call in ast.walk(fn)
            if isinstance(call, ast.Call)
            and isinstance(call.func, ast.Name)
            and call.func.id == "store_project_mutation_lock"
        ]
        assert lock_calls, f"{fn_name} must acquire store_project_mutation_lock"


def test_soulx_worker_clears_mode_and_cache_on_failed_inference(monkeypatch, tmp_path: Path):
    # 1. Worker subprocess main loop clears cache & releases torch memory when _run_real_op raises
    fake_stdin = io.StringIO(
        json.dumps({"op": "render_score", "mode": "svs"}) + "\n" + json.dumps({"op": "ping"}) + "\n"
    )
    fake_stdout = io.StringIO()
    fake_stderr = io.StringIO()
    released: list[bool] = []

    def _failing_real_op(_payload: dict, cache: dict):
        cache["model"] = object()
        cache["config"] = {"mock": True}
        cache["mode"] = "svs"
        raise RuntimeError("cuda oom inside forward")

    monkeypatch.setattr(sys, "stdin", fake_stdin)
    monkeypatch.setattr(sys, "stdout", fake_stdout)
    monkeypatch.setattr(sys, "stderr", fake_stderr)
    monkeypatch.setenv(soulx_worker_engine.WORKER_BACKEND_ENV, "real")
    monkeypatch.setattr(soulx_worker_engine, "_run_real_op", _failing_real_op)
    monkeypatch.setattr(soulx_worker_engine, "_release_torch_cache", lambda: released.append(True))

    rc = soulx_worker_engine._worker_main()
    assert rc == 0
    replies = [json.loads(line) for line in fake_stdout.getvalue().splitlines() if line.strip()]
    assert len(replies) == 2
    assert replies[0]["ok"] is False and "cuda oom" in replies[0]["error"]
    assert replies[1]["op"] == "ping" and replies[1]["loaded_mode"] is None
    assert len(released) >= 1

    # 2. Host SoulXWorkerManager resets _current_mode and SoulXSingerEngine._warm_resident_gb returns 0.0
    manager = soulx_worker_engine.SoulXWorkerManager(tmp_path / "SoulX-Singer", device="cuda")

    class _FakeProc:
        pid = 99999
        stdin = io.StringIO()
        stdout = io.StringIO(json.dumps({"ok": False, "error": "build_model exploded"}) + "\n")
        stderr = None

        @staticmethod
        def poll():
            return None

    fake_proc = _FakeProc()
    monkeypatch.setattr(manager, "_ensure_process", lambda: fake_proc)
    engine = SoulXSingerEngine(repo_path=tmp_path / "SoulX-Singer", device="cuda")
    engine._worker = manager
    monkeypatch.setattr(engine, "_should_use_warm_worker", lambda: True)
    monkeypatch.setattr(manager, "is_alive", lambda: True)

    with pytest.raises(EngineUnavailable, match="build_model exploded"):
        manager.request({"op": "render_score", "model_path": str(tmp_path / "model.pt")})

    assert manager.current_mode is None
    assert manager.status()["model_path"] is None
    assert engine._warm_resident_gb("svs") == 0.0
    assert isinstance(SimpleNamespace(mode=manager.current_mode).mode, type(None))
