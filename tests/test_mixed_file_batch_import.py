import json
import os
import subprocess
import sys
from pathlib import Path

from fastapi.testclient import TestClient

import bdf_studio.mcp_server as mcp_module
import bdf_studio.server.app as app_module
from bdf_studio.core.mixed_file_imports import place_imported_mixed_file_batch
from bdf_studio.core.models import Project, TrackType
from bdf_studio.core.project_store import ProjectStore
from bdf_studio.importers.ufdata import import_ufdata
from tests.test_audio_file_drag_import import write_wav
from tests.test_ufdata import SAMPLE

ROOT = Path(__file__).resolve().parents[1]


def write_score(path: Path) -> Path:
    path.write_text(json.dumps(SAMPLE), encoding="utf-8")
    return path


def test_mixed_batch_preserves_heterogeneous_drop_order_and_file_zero(tmp_path):
    audio = write_wav(tmp_path / "lead.wav", 0.5)
    score_path = write_score(tmp_path / "choir.ufdata")
    copied_audio = tmp_path / "copied-lead.wav"
    copied_audio.write_bytes(audio.read_bytes())
    items = [
        ("audio", (copied_audio, "lead.wav"), "lead.wav"),
        ("score", ("ufdata", import_ufdata(score_path)), "choir.ufdata"),
    ]
    project = Project(title="Mixed batch", ppq=480)
    result = place_imported_mixed_file_batch(project, items, start_ticks=480)
    assert result["files_imported"] == 2
    assert result["audio_files_imported"] == 1
    assert [track.name for track in project.tracks] == ["Audio — lead", "Lead", "Harmony"]
    assert [track.type for track in project.tracks] == [TrackType.AUDIO, TrackType.VOCAL, TrackType.VOCAL]
    assert project.tracks[0].clips[0].start_ticks == 480
    assert all(track.notes and track.notes[0].start_ticks == 480 for track in project.tracks[1:])
    assert [file["kind"] for file in result["file_results"]] == ["audio", "score"]
    assert result["clips"][0].id == project.tracks[0].clips[0].id

    before = project.model_dump(mode="json")
    try:
        place_imported_mixed_file_batch(project, [items[0], ("score", ("ufdata", import_ufdata(score_path)), "bad.ufdata")], -1)
    except ValueError:
        pass
    else:
        raise AssertionError("negative mixed start should fail")
    assert project.model_dump(mode="json") == before


def test_import_arrangement_files_endpoint_success_and_atomic_malformed_cleanup(tmp_path, monkeypatch):
    monkeypatch.setattr(app_module, "UPLOADS", tmp_path / "uploads")
    (tmp_path / "uploads").mkdir()
    store = ProjectStore(tmp_path / "api-projects")
    monkeypatch.setattr(app_module, "store", store)
    project = Project(title="Mixed API", ppq=480)
    store.save(project)
    audio = write_wav(tmp_path / "take.wav", 0.5)
    score = write_score(tmp_path / "choir.ufdata")
    client = TestClient(app_module.app)

    with score.open("rb") as score_handle, audio.open("rb") as audio_handle:
        response = client.post(
            f"/api/projects/{project.id}/import-arrangement-files",
            files=[("files", ("choir.ufdata", score_handle, "application/json")), ("files", ("take.wav", audio_handle, "audio/wav"))],
            data={"start_ticks": "480"},
        )
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["files_imported"] == 2
    assert payload["audio_files_imported"] == 1
    assert [file["kind"] for file in payload["file_results"]] == ["score", "audio"]
    assert [track["name"] for track in payload["tracks"]] == ["Lead", "Harmony", "Audio — take"]
    assert len(list((tmp_path / "uploads").iterdir())) == 1

    before_project = store.get(project.id).model_dump(mode="json")
    before_uploads = sorted(path.name for path in (tmp_path / "uploads").iterdir())
    bad_audio = tmp_path / "bad.wav"
    bad_audio.write_bytes(b"not audio")
    with score.open("rb") as score_handle, bad_audio.open("rb") as bad_handle:
        malformed = client.post(
            f"/api/projects/{project.id}/import-arrangement-files",
            files=[("files", ("choir.ufdata", score_handle, "application/json")), ("files", ("bad.wav", bad_handle, "audio/wav"))],
            data={"start_ticks": "960"},
        )
    assert malformed.status_code == 422
    assert store.get(project.id).model_dump(mode="json") == before_project
    assert sorted(path.name for path in (tmp_path / "uploads").iterdir()) == before_uploads

    pure_score = client.post(
        f"/api/projects/{project.id}/import-arrangement-files",
        files=[("files", ("one.ufdata", json.dumps(SAMPLE), "application/json")), ("files", ("two.ufdata", json.dumps(SAMPLE), "application/json"))],
    )
    assert pure_score.status_code == 422
    mixed_other = client.post(
        f"/api/projects/{project.id}/import-arrangement-files",
        files=[("files", ("choir.ufdata", json.dumps(SAMPLE), "application/json")), ("files", ("notes.txt", b"x", "text/plain"))],
    )
    assert mixed_other.status_code == 422


def test_import_arrangement_files_cli_and_mcp(tmp_path, monkeypatch):
    audio = write_wav(tmp_path / "agent.wav", 0.25)
    score = write_score(tmp_path / "choir.ufdata")

    mcp_data = tmp_path / "mcp-data"
    (mcp_data / "uploads").mkdir(parents=True)
    monkeypatch.setattr(mcp_module, "DATA", mcp_data)
    mcp_store = ProjectStore(mcp_data / "projects")
    monkeypatch.setattr(mcp_module, "store", mcp_store)
    mcp_project = mcp_store.create("MCP mixed batch")
    mcp_result = json.loads(mcp_module.import_arrangement_files_into_project(mcp_project.id, [str(audio), str(score)], start_ticks=240))
    assert mcp_result["files_imported"] == 2
    assert [file["kind"] for file in mcp_result["file_results"]] == ["audio", "score"]
    assert mcp_result["audio_files_imported"] == 1

    cli_data = tmp_path / "cli-data"
    env = dict(os.environ, BDF_STUDIO_DATA_DIR=str(cli_data), BDF_STUDIO_CI_SYNTH_FIXTURE="1")
    cmd = [sys.executable, "-m", "bdf_studio.cli"]
    created = subprocess.run(cmd + ["create-project", "--title", "CLI mixed batch"], cwd=ROOT, env=env, encoding="utf-8", capture_output=True)
    assert created.returncode == 0, created.stderr
    project_id = json.loads(created.stdout)["id"]
    imported = subprocess.run(cmd + ["import-arrangement-files", project_id, str(score), str(audio), "--start-ticks", "240"], cwd=ROOT, env=env, encoding="utf-8", capture_output=True)
    assert imported.returncode == 0, imported.stderr
    cli_result = json.loads(imported.stdout)
    assert cli_result["files_imported"] == 2
    assert [file["kind"] for file in cli_result["file_results"]] == ["score", "audio"]
    assert len(list((cli_data / "uploads").iterdir())) == 1
