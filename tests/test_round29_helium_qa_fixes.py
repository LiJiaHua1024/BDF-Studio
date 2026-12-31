"""Regression tests for Wave 29 Helium QA backend, engine, and Tauri fixes."""
from __future__ import annotations

import ast
import inspect
import threading
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf
from fastapi.testclient import TestClient
from pydantic import ValidationError

from bdf_studio.core import (
    diffsinger_library,
    fx_library,
    instrument_library,
    sound_pool,
    voice_library,
)
from bdf_studio.core.models import Vibrato
from bdf_studio.engines import diffsinger_phonemes, soulx
from bdf_studio.server import app as app_mod

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_w29_d5_01_and_04_remote_guards_and_symlink_rejection(tmp_path: Path, monkeypatch):
    app_src = (REPO_ROOT / "bdf_studio" / "server" / "app.py").read_text(encoding="utf-8")
    assert 'raise HTTPException(403, "opening host directories is disabled in remote mode")' in app_src
    assert 'local path DiffSinger import is disabled in remote mode' in app_src

    monkeypatch.setattr(app_mod, "is_remote_mode", lambda: True)
    monkeypatch.delenv("BDF_STUDIO_ALLOW_REMOTE_INSTALL", raising=False)
    monkeypatch.delenv("BDF_STUDIO_API_TOKEN", raising=False)
    client = TestClient(app_mod.app)
    # Fail-closed remote auth requires a configured token before route guards execute.
    assert client.post("/api/system/log/open-directory").status_code == 401
    assert client.post("/api/diffsinger/import", json={"path": str(tmp_path)}).status_code == 401
    monkeypatch.setenv("BDF_STUDIO_API_TOKEN", "w29-remote-test-token")
    headers = {"X-BDF-Studio-Token": "w29-remote-test-token"}
    r_log = client.post("/api/system/log/open-directory", headers=headers)
    assert r_log.status_code == 403
    r_ds = client.post("/api/diffsinger/import", json={"path": str(tmp_path)}, headers=headers)
    assert r_ds.status_code == 403

    # DiffSinger _import_directory rejects symlinked entries before copying
    lib = diffsinger_library.DiffSingerLibrary(tmp_path / "ds_lib")
    src = tmp_path / "vb"
    src.mkdir()
    (src / "dsconfig.yaml").write_text("acoustic: model.onnx\n", encoding="utf-8")
    outside = tmp_path / "secret.txt"
    outside.write_text("secret", encoding="utf-8")
    link = src / "evil_link.txt"
    try:
        link.symlink_to(outside)
    except OSError:
        pytest.skip("symlinks unavailable in this environment")
    with pytest.raises(ValueError, match="symlink"):
        lib._import_directory(src, name_hint="vb", kind_hint="voicebank")


def test_w29_d5_02_root_locks_are_contextmanagers_and_reentrant(tmp_path: Path):
    for mod, lock_name in (
        (voice_library, ".voice_library.lock"),
        (fx_library, ".fx_library.lock"),
        (instrument_library, ".instrument_library.lock"),
    ):
        root = tmp_path / mod.__name__.rsplit(".", 1)[-1]
        root.mkdir()
        assert "exclusive_file_lock" in inspect.getsource(mod._lock_for_root)
        # Re-entrant acquisition on the same thread must not deadlock.
        done = threading.Event()

        def _worker(m=mod, r=root, ev=done):
            with m._lock_for_root(r):
                with m._lock_for_root(r):
                    ev.set()

        t = threading.Thread(target=_worker)
        t.start()
        t.join(timeout=2.0)
        assert done.is_set()
        assert (root / lock_name).exists()


def test_w29_d5_03_upload_suffix_allowlist_and_sanitization():
    for allowed in (".bdf-template.zip", ".musicxml", ".mid", ".ustx", ".zip"):
        assert app_mod._safe_upload_tempfile_suffix(allowed) == allowed
    for bad in ("/../evil.sh", ".tar.gz", ".bad suffix", ""):
        assert app_mod._safe_upload_tempfile_suffix(bad) == ".bin"
    app_src = (REPO_ROOT / "bdf_studio" / "server" / "app.py").read_text(encoding="utf-8")
    assert "safe_suffix = _safe_upload_tempfile_suffix(suffix)" in app_src
    assert 'if suffix not in {".mid", ".midi"}:' in app_src
    assert 'detail="MIDI import requires .mid or .midi"' in app_src
    assert 'if suffix not in {".ustx", ".zip"}:' in app_src
    assert 'detail="USTX import requires .ustx or .zip"' in app_src


def test_w29_d5_05_and_10_mcp_cancel_quote_lock_and_offloop():
    mcp_src = (REPO_ROOT / "bdf_studio" / "mcp_server.py").read_text(encoding="utf-8")
    assert 'encoded_job_id = urllib.parse.quote(str(job_id), safe="")' in mcp_src
    assert "/api/jobs/{encoded_job_id}/cancel" in mcp_src
    assert "return dumps(service.cancel_offline_job(job_id).model_dump(mode=\"json\"))" in mcp_src
    rs_src = (REPO_ROOT / "bdf_studio" / "server" / "render_service.py").read_text(encoding="utf-8")
    assert "def cancel_offline_job(self, job_id: str)" in rs_src
    assert "with self._state_lock:\n                self.jobs[job_id] = updated" in rs_src
    assert "await asyncio.to_thread(core_media_entry, imported[\"audio_path\"])" in mcp_src
    assert "await asyncio.to_thread(notify_media, media_entry, \"created\")" in mcp_src


def test_w29_d5_06_handoff_remote_root_guard():
    app_src = (REPO_ROOT / "bdf_studio" / "server" / "app.py").read_text(encoding="utf-8")
    assert "def _require_handoff_root_allowed(" in app_src
    assert app_src.count("_require_handoff_root_allowed(") >= 8


def test_w29_d5_07_cli_video_compose_cancels_orphan_job():
    cli_src = (REPO_ROOT / "bdf_studio" / "cli.py").read_text(encoding="utf-8")
    idx = cli_src.index("def cmd_video_compose(")
    body = cli_src[idx:idx + 1800]
    assert 'raise KeyError("video composer session not found")' in body
    assert "service.cancel_job(job.id)" in body


def test_w29_d5_08_vibrato_frequency_validation():
    for bad in (0.0, -5.0, 201.0, float("nan"), float("inf")):
        with pytest.raises(ValidationError):
            Vibrato(frequency_hz=bad)
    v = Vibrato(frequency_hz=6.0)
    assert v.frequency_hz == 6.0
    assert Vibrato(frequency_hz=100.0).frequency_hz == 100.0
    ustx_src = (REPO_ROOT / "bdf_studio" / "exporters" / "ustx.py").read_text(encoding="utf-8")
    assert "max(0.1, float(note.vibrato.frequency_hz))" in ustx_src


def test_w29_d5_09_sound_pool_delete_confined(tmp_path: Path):
    pool_dir = tmp_path / "pool"
    pool_dir.mkdir()
    outside = tmp_path / "precious.wav"
    sf.write(str(outside), np.zeros(100, dtype=np.float32), 24000)
    sound_pool.save_pool_index(
        pool_dir,
        [{"id": "sp_1", "file": "../precious.wav", "title": "escape"}],
    )
    sound_pool.delete_pool_entry(pool_dir, "sp_1")
    assert outside.exists()


def test_w29_d6_01_tauri_close_flow_acked_guard():
    lib_rs = (REPO_ROOT / "src-tauri" / "src" / "lib.rs").read_text(encoding="utf-8")
    assert "let Some(double_click) = begin_window_close_request(&shared, &label, effective_dirty) else {\n        return;\n    };" in lib_rs
    assert "if is_window_close_allowed(&shared, &label)\n                || is_window_prompt_acked(&shared, &label)" in lib_rs


def test_w29_d6_02_soulx_cli_validates_wav_usability():
    src = inspect.getsource(soulx)
    assert "_generated_wav_is_usable" in src
    assert src.count("if not used_warm and not _generated_wav_is_usable(generated):") == 2


def test_w29_d6_03_diffsinger_mixed_rejects_unsupported_chars():
    src = inspect.getsource(diffsinger_phonemes)
    assert "unsupported characters in mixed DiffSinger lyric" in src
    assert "unsupported characters in mixed Cantonese/English DiffSinger lyric" in src


def test_w29_edited_python_files_parse():
    for rel in (
        "bdf_studio/server/app.py",
        "bdf_studio/core/diffsinger_library.py",
        "bdf_studio/core/voice_library.py",
        "bdf_studio/core/fx_library.py",
        "bdf_studio/core/instrument_library.py",
        "bdf_studio/core/sound_pool.py",
        "bdf_studio/core/models.py",
        "bdf_studio/exporters/ustx.py",
        "bdf_studio/cli.py",
        "bdf_studio/mcp_server.py",
        "bdf_studio/engines/soulx.py",
        "bdf_studio/engines/diffsinger_phonemes.py",
    ):
        ast.parse((REPO_ROOT / rel).read_text(encoding="utf-8"), filename=rel)
