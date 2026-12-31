"""Regression tests for Stage 2B desktop audio import error handling."""
from __future__ import annotations

from unittest.mock import patch

from fastapi.testclient import TestClient


def _make_desktop_client(tmp_path, monkeypatch):
    monkeypatch.setenv("BDF_STUDIO_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("BDF_STUDIO_DESKTOP_SHELL", "tauri")
    monkeypatch.setenv("BDF_STUDIO_DESKTOP_TOKEN", "test-desktop-token")
    import bdf_studio.server.app as app_module

    client = TestClient(app_module.app)
    headers = {"X-BDF-Studio-Desktop-Token": "test-desktop-token"}
    return app_module, client, headers


def test_desktop_audio_clip_import_turns_runtime_error_into_422(tmp_path, monkeypatch):
    app_module, client, headers = _make_desktop_client(tmp_path, monkeypatch)
    audio_file = tmp_path / "sample.wav"
    audio_file.write_bytes(b"RIFF....WAVE")
    created = client.post("/api/projects", json={"title": "AudioClipRuntimeError"})
    assert created.status_code == 200
    project_id = created.json()["id"]

    with (
        patch.object(app_module, "validate_readable_file", return_value=audio_file),
        patch.object(app_module, "probe_audio_file", side_effect=RuntimeError("decoder boom")),
    ):
        resp = client.post(
            "/api/desktop/import/audio-clip",
            headers=headers,
            json={"project_id": project_id, "path": str(audio_file), "start_ticks": 0},
        )
    assert resp.status_code == 422
    assert "decoder boom" in resp.json()["detail"]


def test_desktop_audio_files_import_turns_runtime_error_into_422(tmp_path, monkeypatch):
    app_module, client, headers = _make_desktop_client(tmp_path, monkeypatch)
    audio_file = tmp_path / "batch.wav"
    audio_file.write_bytes(b"RIFF....WAVE")
    created = client.post("/api/projects", json={"title": "AudioFilesRuntimeError"})
    assert created.status_code == 200
    project_id = created.json()["id"]

    with (
        patch.object(app_module, "validate_readable_file", return_value=audio_file),
        patch.object(app_module, "copy_audio_imports_to_uploads", side_effect=RuntimeError("batch copy boom")),
    ):
        resp = client.post(
            "/api/desktop/import/audio-files",
            headers=headers,
            json={"project_id": project_id, "paths": [str(audio_file)], "start_ticks": 0},
        )
    assert resp.status_code == 422
    assert "batch copy boom" in resp.json()["detail"]


def test_start_ps1_exports_trimmed_hf_endpoint_and_has_zero_ast_errors():
    import subprocess
    import sys
    from pathlib import Path

    repo_root = Path(__file__).resolve().parents[1]
    start_ps1 = repo_root / "start.ps1"
    ps1_text = start_ps1.read_text(encoding="utf-8")
    assert "$env:HF_ENDPOINT = $HfEndpoint" in ps1_text
    assert "[string]::IsNullOrWhiteSpace($HfEndpoint)" in ps1_text

    if sys.platform == "win32":
        kwargs = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)}
        ast_check = subprocess.run(
            [
                "powershell.exe",
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                (
                    f"$t=$null; $e=$null; "
                    f"[void][System.Management.Automation.Language.Parser]::ParseFile('{start_ps1}', [ref]$t, [ref]$e); "
                    f"if ($e.Count -gt 0) {{ $e | Out-String | Write-Error; exit 1 }}; "
                    f"Write-Output 'AST_ERRORS=0'"
                ),
            ],
            capture_output=True,
            text=True,
            timeout=20,
            **kwargs,
        )
        assert ast_check.returncode == 0, ast_check.stderr
        assert "AST_ERRORS=0" in ast_check.stdout


def test_main_close_modal_hooks_live_dirty_subwindows_refresh_without_23rd_ipc():
    from pathlib import Path

    repo_root = Path(__file__).resolve().parents[1]
    app_tsx = (repo_root / "frontend" / "src" / "App.tsx").read_text(encoding="utf-8")
    lib_rs = (repo_root / "src-tauri" / "src" / "lib.rs").read_text(encoding="utf-8")

    assert "__bdfStudioDirtySubwindowsChanged" in app_tsx
    assert "__bdfStudioDirtySubwindowsChanged" in lib_rs
    assert "should_navigate_existing_subwindow" in lib_rs
    assert "reset_close_states_on_sidecar_crash" in lib_rs
