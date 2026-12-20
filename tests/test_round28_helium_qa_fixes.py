"""Regression tests for Wave 28 Helium QA backend, engine, and Tauri fixes."""
from __future__ import annotations

import ast
import inspect
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
import soundfile as sf

from bdf_studio.core import fx_library, handoff, media_library, project_locks
from bdf_studio.core.project_store import ProjectStore
from bdf_studio.engines import diffsinger as diffsinger_mod
from bdf_studio.engines import midi_ddsp as midi_ddsp_mod
from bdf_studio.engines import speech as speech_mod

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_w28_d5_01_and_02_app_vocal_mix_and_handoff_guards():
    app_src = (REPO_ROOT / "bdf_studio" / "server" / "app.py").read_text(encoding="utf-8")
    assert "stored = get_project(project_id)" in app_src
    assert 'render_service._project_dir(stored.id) / "vocal_independent_mixes"' in app_src
    assert 'existing = handoff_service.settings().get("directory")' in app_src
    assert "existing = handoff_service.configured_directory()" not in app_src


def test_w28_d5_03_media_library_locking():
    assert hasattr(media_library, "media_library_lock")
    for fn in (
        media_library.upsert_smart_collection,
        media_library.delete_smart_collection,
        media_library.update_media_organization,
        media_library.rename_media,
        media_library.delete_media_file,
    ):
        assert "media_library_lock(" in inspect.getsource(fn)
    app_src = (REPO_ROOT / "bdf_studio" / "server" / "app.py").read_text(encoding="utf-8")
    assert "with media_library_lock(UPLOADS):" in app_src


def test_w28_d5_04_and_05_shared_reads_in_handoff_and_service_discovery():
    handoff_src = inspect.getsource(handoff.HandoffService._scan_entries)
    assert 'read_text_shared(current_path / "handoff_manifest.json"' in handoff_src
    assert "read_text_shared(current_path / sidecar_name" in handoff_src

    sd_src = (REPO_ROOT / "bdf_studio" / "core" / "service_discovery.py").read_text(encoding="utf-8")
    assert "read_text_shared(path" in sd_src
    assert "read_text_shared(runtime_discovery_path()" in sd_src
    assert ".read_text(" not in sd_src


def test_w28_d5_06_and_07_mcp_offloop_and_render_service_uuid():
    mcp_src = (REPO_ROOT / "bdf_studio" / "mcp_server.py").read_text(encoding="utf-8")
    assert "def _commit_video_session():" in mcp_src
    assert "await asyncio.to_thread(_commit_video_session)" in mcp_src
    assert "service.cancel_job, job.id" in mcp_src
    assert "def _commit_vocal_to_midi():" in mcp_src
    assert "await asyncio.to_thread(_commit_vocal_to_midi)" in mcp_src

    rs_src = (REPO_ROOT / "bdf_studio" / "server" / "render_service.py").read_text(encoding="utf-8")
    assert 'f"analyze:{project_id}:{time.time_ns()}:{uuid.uuid4().hex}"' in rs_src
    assert 'f"{project_id}:{time.time_ns()}:{uuid.uuid4().hex}"' in rs_src


def test_w28_d5_08_project_locks_and_fx_library_validation(tmp_path: Path):
    store = ProjectStore(tmp_path / "projects")
    for bad in ("../escape", "CON", "nul", "a/b", "has space"):
        with pytest.raises(ValueError, match="Invalid project id"):
            project_locks._project_lock_identity(store, bad)
        with pytest.raises(KeyError):
            fx_library._safe_chain_id(bad)

    app_src = (REPO_ROOT / "bdf_studio" / "server" / "app.py").read_text(encoding="utf-8")
    assert 'return JSONResponse({"detail": "Invalid project id"}, status_code=400)' in app_src


def test_w28_d5_09_delete_diffsinger_validates_before_unload():
    app_src = (REPO_ROOT / "bdf_studio" / "server" / "app.py").read_text(encoding="utf-8")
    vb_idx = app_src.index("def delete_diffsinger_voicebank(")
    vb_body = app_src[vb_idx:vb_idx + 400]
    assert vb_body.index("get_voicebank(") < vb_body.index(".unload()")

    voc_idx = app_src.index("def delete_diffsinger_vocoder(")
    voc_body = app_src[voc_idx:voc_idx + 800]
    assert voc_body.index("get_vocoder(") < voc_body.index(".unload()")
    assert voc_body.index('voc.source != "standalone"') < voc_body.index(".unload()")


def test_w28_d6_01_diffsinger_variance_non_finite_guards():
    src = (REPO_ROOT / "bdf_studio" / "engines" / "diffsinger.py").read_text(encoding="utf-8")
    assert "if not np.isfinite(arr).all():" in src
    assert "or not np.isfinite(base_b).all()" in src
    assert "or not np.isfinite(base_t).all()" in src
    assert "or not np.isfinite(base_e).all()" in src
    assert "or not np.isfinite(base_v).all()" in src
    assert hasattr(diffsinger_mod, "DiffSingerEngine")


def test_w28_d6_02_and_03_midi_ddsp_and_speech_non_finite_guards(tmp_path: Path):
    ddsp_src = inspect.getsource(midi_ddsp_mod)
    assert "not np.isfinite(audio).all()" in ddsp_src
    ddsp_render_src = (REPO_ROOT / "bdf_studio" / "engines" / "midi_ddsp_render.py").read_text(encoding="utf-8")
    assert 'raise RuntimeError("MIDI-DDSP produced non-finite instrument audio")' in ddsp_render_src

    speech_src = inspect.getsource(speech_mod)
    assert "Piper synthesized non-finite audio for speaker turn" in speech_src
    assert "Piper synthesized non-finite audio for this speech row" in speech_src

    bad_wav = tmp_path / "bad_nan.wav"
    sf.write(str(bad_wav), np.array([0.0, np.nan, 0.2], dtype=np.float32), 24000, subtype="FLOAT")
    with pytest.raises(RuntimeError, match="non-finite"):
        speech_mod.apply_true_peak_ceiling(bad_wav)


def test_w28_d6_04_tauri_subwindow_checks_ready():
    lib_rs = (REPO_ROOT / "src-tauri" / "src" / "lib.rs").read_text(encoding="utf-8")
    assert "let (ready, port) = state.status.lock().map(|s| (s.ready, s.port)).unwrap_or((false, 0));" in lib_rs
    assert "if !ready || port == 0 {" in lib_rs


def test_w28_edited_python_files_parse():
    _ = SimpleNamespace()
    for rel in (
        "bdf_studio/core/media_library.py",
        "bdf_studio/core/handoff.py",
        "bdf_studio/core/service_discovery.py",
        "bdf_studio/core/project_locks.py",
        "bdf_studio/core/fx_library.py",
        "bdf_studio/server/render_service.py",
        "bdf_studio/server/app.py",
        "bdf_studio/mcp_server.py",
        "bdf_studio/engines/diffsinger.py",
        "bdf_studio/engines/midi_ddsp.py",
        "bdf_studio/engines/midi_ddsp_render.py",
        "bdf_studio/engines/speech.py",
    ):
        ast.parse((REPO_ROOT / rel).read_text(encoding="utf-8"), filename=rel)
