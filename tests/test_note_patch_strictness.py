import json
import os
import subprocess
import sys

import pytest
from fastapi.testclient import TestClient

import bdf_studio.server.app as app_module
from bdf_studio.core.models import Note
from bdf_studio.core.project_store import ProjectStore


def create_project(data):
    store = ProjectStore(data / "projects")
    project = store.create("Strict Note Patch")
    track = project.tracks[0]
    track.language = "en"
    note = track.add_note(Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="hello"))
    store.save(project)
    return project, track, note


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


def assert_note_unchanged(data, project, note):
    stored = ProjectStore(data / "projects").get(project.id)
    current = stored.tracks[0].notes[0]
    assert current.id == note.id
    assert current.lyric == "hello"
    assert current.pitch == 60


def test_cli_note_patch_rejects_unknown_and_structural_fields_without_mutation(tmp_path):
    data = tmp_path / "data"
    project, track, note = create_project(data)

    typo = run_cli_raw(data, "update-note", project.id, track.id, note.id, '{"lyrics":"hey"}')
    assert typo.returncode != 0
    assert "unknown note field" in typo.stderr + typo.stdout
    assert_note_unchanged(data, project, note)

    structural = run_cli_raw(data, "update-note", project.id, track.id, note.id, '{"id":"note_forged"}')
    assert structural.returncode != 0
    assert "structural note field" in structural.stderr + structural.stdout
    assert_note_unchanged(data, project, note)

    valid = run_cli(data, "update-note", project.id, track.id, note.id, '{"lyric":"hey","pitch":64}')
    assert valid["lyric"] == "hey"
    assert valid["pitch"] == 64
    stored = ProjectStore(data / "projects").get(project.id)
    assert stored.tracks[0].notes[0].lyric == "hey"


@pytest.mark.asyncio
async def test_mcp_note_patch_rejects_unknown_fields_without_mutation(tmp_path):
    pytest.importorskip("mcp")
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    data = tmp_path / "data"
    project, track, note = create_project(data)
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(data)
    env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
    params = StdioServerParameters(command=sys.executable, args=["-m", "bdf_studio.mcp_server", "--transport", "stdio", "--legacy-tools"], env=env)
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            result = await session.call_tool("update_note", {"project_id": project.id, "track_id": track.id, "note_id": note.id, "patch": {"lyrics": "hey"}})
            assert result.isError
            assert "unknown note field" in result.content[0].text
    assert_note_unchanged(data, project, note)


def test_rest_note_patch_rejects_unknown_and_structural_fields(tmp_path, monkeypatch):
    data = tmp_path / "data"
    project, track, note = create_project(data)
    monkeypatch.setattr(app_module, "store", ProjectStore(data / "projects"))
    client = TestClient(app_module.app)

    response = client.patch(f"/api/projects/{project.id}/tracks/{track.id}/notes/{note.id}", json={"lyrics": "hey"})
    assert response.status_code == 422
    assert "unknown note field" in response.text
    response = client.patch(f"/api/projects/{project.id}/tracks/{track.id}/notes/{note.id}", json={"id": "note_forged"})
    assert response.status_code == 422
    assert "structural note field" in response.text
    assert_note_unchanged(data, project, note)
