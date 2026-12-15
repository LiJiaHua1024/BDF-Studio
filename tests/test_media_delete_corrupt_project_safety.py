import json
import os
import subprocess
import sys
from pathlib import Path

import numpy as np
import soundfile as sf
from fastapi.testclient import TestClient

import bdf_studio.mcp_server as mcp_server
import bdf_studio.server.app as app_module
from bdf_studio.core.media_library import delete_media_file
from bdf_studio.core.project_store import ProjectStore

ROOT = Path(__file__).resolve().parents[1]


def make_media(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    sf.write(path, np.zeros(1200, dtype=np.float32), 12000)
    return path


def corrupt_project(store: ProjectStore):
    project = store.create("possibly references media")
    path = store.path_for(project.id)
    path.write_text("{ not valid json", encoding="utf-8")
    return project, path


def test_core_media_delete_fails_closed_when_project_usage_is_unknown(tmp_path):
    store = ProjectStore(tmp_path / "projects")
    media = make_media(tmp_path / "uploads" / "take.wav")
    corrupt_project(store)

    try:
        delete_media_file(store, tmp_path / "uploads", media.name)
        raise AssertionError("delete must not continue when project usage is unknown")
    except ValueError as exc:
        assert "cannot verify media usage" in str(exc)
        assert "unreadable" in str(exc)
    assert media.is_file()


def test_rest_media_delete_returns_409_and_preserves_media_until_corrupt_project_is_removed(tmp_path, monkeypatch):
    store = ProjectStore(tmp_path / "projects")
    uploads = tmp_path / "uploads"
    media = make_media(uploads / "take.wav")
    _, corrupt_path = corrupt_project(store)
    monkeypatch.setattr(app_module, "store", store)
    monkeypatch.setattr(app_module, "UPLOADS", uploads)
    client = TestClient(app_module.app)

    blocked = client.delete(f"/api/media/{media.name}")
    assert blocked.status_code == 409
    assert "cannot verify media usage" in blocked.json()["detail"]
    assert media.is_file()

    corrupt_path.unlink()
    deleted = client.delete(f"/api/media/{media.name}")
    assert deleted.status_code == 200, deleted.text
    assert not media.exists()


def test_mcp_media_delete_fails_closed_when_project_usage_is_unknown(tmp_path, monkeypatch):
    monkeypatch.setattr(mcp_server, "DATA", tmp_path)
    store = ProjectStore(tmp_path / "projects")
    monkeypatch.setattr(mcp_server, "store", store)
    media = make_media(tmp_path / "uploads" / "take.wav")
    corrupt_project(store)

    try:
        mcp_server.delete_media(media.name)
        raise AssertionError("MCP delete must not continue when project usage is unknown")
    except ValueError as exc:
        assert "cannot verify media usage" in str(exc)
    assert media.is_file()


def test_cli_media_delete_fails_closed_when_project_usage_is_unknown(tmp_path):
    media = make_media(tmp_path / "uploads" / "take.wav")
    store = ProjectStore(tmp_path / "projects")
    corrupt_project(store)
    env = dict(os.environ, BDF_STUDIO_DATA_DIR=str(tmp_path), BDF_STUDIO_CI_SYNTH_FIXTURE="1")
    result = subprocess.run(
        [sys.executable, "-m", "bdf_studio.cli", "delete-media", media.name],
        cwd=ROOT,
        env=env,
        encoding="utf-8",
        capture_output=True,
        timeout=20,
    )
    assert result.returncode != 0
    payload = json.loads(result.stdout)
    assert "cannot verify media usage" in payload["error"]
    assert media.is_file()
