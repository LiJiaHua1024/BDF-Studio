import json
import os
import subprocess
import sys

import pytest
from fastapi.testclient import TestClient

import openace.server.app as app_module
from openace.core.project_store import ProjectStore


def create_project(data):
    store = ProjectStore(data / "projects")
    project = store.create("Strict Note Creation")
    track = project.tracks[0]
    track.language = "en"
    store.save(project)
    return project, track


def run_cli_raw(data, *args):
    env = os.environ.copy()
    env["OPENACE_DATA_DIR"] = str(data)
    env["OPENACE_CI_SYNTH_FIXTURE"] = "1"
    return subprocess.run(
        [sys.executable, "-m", "openace.cli", *args],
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


def stored_notes(data, project):
    return ProjectStore(data / "projects").get(project.id).tracks[0].notes


def test_cli_batch_note_creation_rejects_unknown_and_identity_fields(tmp_path):
    data = tmp_path / "data"
    project, track = create_project(data)

    typo = run_cli_raw(data, "batch-add-notes", project.id, track.id, '[{"start_ticks":0,"duration_ticks":480,"pitch":60,"lyrics":"hey"}]')
    assert typo.returncode != 0
    assert "unknown note field" in typo.stderr + typo.stdout
    assert stored_notes(data, project) == []

    forged = run_cli_raw(data, "batch-add-notes", project.id, track.id, '[{"id":"note_forged","start_ticks":0,"duration_ticks":480,"pitch":60,"lyric":"hey"}]')
    assert forged.returncode != 0
    assert "server-minted note id" in forged.stderr + forged.stdout
    assert stored_notes(data, project) == []

    valid = run_cli(data, "batch-add-notes", project.id, track.id, '[{"start_ticks":0,"duration_ticks":480,"pitch":60,"lyric":"hey","velocity":88}]')
    assert valid[0]["lyric"] == "hey"
    assert valid[0]["velocity"] == 88
    assert valid[0]["id"] != "note_forged"
    assert stored_notes(data, project)[0].lyric == "hey"


@pytest.mark.asyncio
async def test_mcp_batch_note_creation_rejects_unknown_fields_without_mutation(tmp_path):
    pytest.importorskip("mcp")
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    data = tmp_path / "data"
    project, track = create_project(data)
    env = os.environ.copy()
    env["OPENACE_DATA_DIR"] = str(data)
    env["OPENACE_CI_SYNTH_FIXTURE"] = "1"
    params = StdioServerParameters(command=sys.executable, args=["-m", "openace.mcp_server", "--transport", "stdio"], env=env)
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            result = await session.call_tool(
                "batch_add_notes",
                {"project_id": project.id, "track_id": track.id, "notes": [{"start_ticks": 0, "duration_ticks": 480, "pitch": 60, "lyrics": "hey"}]},
            )
            assert result.isError
            assert "unknown note field" in result.content[0].text
    assert stored_notes(data, project) == []


def test_rest_note_creation_rejects_unknown_fields(tmp_path, monkeypatch):
    data = tmp_path / "data"
    project, track = create_project(data)
    monkeypatch.setattr(app_module, "store", ProjectStore(data / "projects"))
    client = TestClient(app_module.app)

    response = client.post(
        f"/api/projects/{project.id}/tracks/{track.id}/notes",
        json={"start_ticks": 0, "duration_ticks": 480, "pitch": 60, "lyrics": "hey"},
    )
    assert response.status_code == 422
    assert stored_notes(data, project) == []

    valid = client.post(
        f"/api/projects/{project.id}/tracks/{track.id}/notes",
        json={"start_ticks": 0, "duration_ticks": 480, "pitch": 60, "lyric": "hey"},
    )
    assert valid.status_code == 200, valid.text
    assert valid.json()["lyric"] == "hey"
