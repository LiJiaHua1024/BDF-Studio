import json
import os
import subprocess
import sys

import pytest
from fastapi.testclient import TestClient

import bdf_studio.server.app as app_module
from bdf_studio.core.project_store import ProjectStore


def create_project(data):
    store = ProjectStore(data / "projects")
    project = store.create("Strict Vocal Paste")
    store.save(project)
    return project, project.tracks[0]


def run_cli_raw(data, *args):
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(data)
    env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
    return subprocess.run(
        [sys.executable, "-m", "bdf_studio.cli", *args],
        cwd=os.getcwd(),
        env=env,
        encoding="utf-8",
        capture_output=True,
        timeout=30,
    )


def run_cli(data, *args):
    result = run_cli_raw(data, *args)
    assert result.returncode == 0, result.stderr + result.stdout
    return json.loads(result.stdout)


def stored_track(data, project):
    return ProjectStore(data / "projects").get(project.id).tracks[0]


def note(**extra):
    value = {
        "start_ticks": 0,
        "duration_ticks": 240,
        "pitch": 60,
        "lyric": "aa",
        "phonemes": [{"symbol": "aa", "start_ms": 0.0, "duration_ms": 200.0, "is_vowel": True}],
    }
    value.update(extra)
    return value


def test_rest_vocal_note_paste_rejects_unknown_note_and_nested_keys(tmp_path, monkeypatch):
    data = tmp_path / "data"
    project, track = create_project(data)
    monkeypatch.setattr(app_module, "store", ProjectStore(data / "projects"))
    monkeypatch.setattr(app_module, "DATA", data)
    client = TestClient(app_module.app)
    url = f"/api/projects/{project.id}/tracks/{track.id}/vocal-notes/paste"

    typo = client.post(url, json={"notes": [note(lyrics="aa")], "start_ticks": 0})
    assert typo.status_code == 422
    assert stored_track(data, project).notes == []

    nested = note()
    nested["phonemes"][0]["start"] = 0.0
    nested_typo = client.post(url, json={"notes": [nested], "start_ticks": 0})
    assert nested_typo.status_code == 422
    assert stored_track(data, project).notes == []

    valid = client.post(url, json={"notes": [note()], "start_ticks": 0})
    assert valid.status_code == 200, valid.text
    pasted = valid.json()["notes"]
    assert len(pasted) == 1
    assert pasted[0]["lyric"] == "aa"
    assert pasted[0]["phonemes"][0]["start_ms"] == 0.0


def test_cli_vocal_note_paste_rejects_unknown_note_keys_without_mutation(tmp_path):
    data = tmp_path / "data"
    project, track = create_project(data)

    typo = run_cli_raw(data, "paste-vocal-notes", project.id, track.id, json.dumps([note(lyrics="aa")]), "0")
    assert typo.returncode != 0
    assert "unknown vocal paste note fields" in typo.stderr + typo.stdout
    assert stored_track(data, project).notes == []

    valid = run_cli(data, "paste-vocal-notes", project.id, track.id, json.dumps([note()]), "0")
    assert valid["count"] == 1
    assert valid["notes"][0]["lyric"] == "aa"


def test_rest_multi_vocal_paste_rejects_unknown_operation_keys(tmp_path, monkeypatch):
    data = tmp_path / "data"
    project, track = create_project(data)
    monkeypatch.setattr(app_module, "store", ProjectStore(data / "projects"))
    monkeypatch.setattr(app_module, "DATA", data)
    client = TestClient(app_module.app)

    operation = {"track_id": track.id, "notes": [note()], "start_ticks": 0, "trackId": track.id}
    result = client.post(f"/api/projects/{project.id}/vocal-notes/paste-multi", json={"operations": [operation]})
    assert result.status_code == 422
    assert stored_track(data, project).notes == []


@pytest.mark.asyncio
async def test_mcp_vocal_note_paste_rejects_unknown_note_keys_without_mutation(tmp_path):
    pytest.importorskip("mcp")
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    data = tmp_path / "data"
    project, track = create_project(data)
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(data)
    env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
    params = StdioServerParameters(command=sys.executable, args=["-m", "bdf_studio.mcp_server", "--transport", "stdio", "--legacy-tools"], env=env)
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            result = await session.call_tool(
                "paste_vocal_notes_tool",
                {"project_id": project.id, "track_id": track.id, "notes_json": json.dumps([note(lyrics="aa")]), "start_ticks": 0},
            )
            assert result.isError
            assert "unknown vocal paste note fields" in result.content[0].text
    assert stored_track(data, project).notes == []
