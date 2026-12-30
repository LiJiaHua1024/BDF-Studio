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
