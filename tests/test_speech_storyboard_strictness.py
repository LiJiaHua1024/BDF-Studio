import json
import os
import subprocess
import sys

import pytest
from fastapi.testclient import TestClient

import bdf_studio.server.app as app_module
from bdf_studio.core.project_store import ProjectStore
from bdf_studio.core.speech_storyboard import load_speech_storyboard_rows


def create_project(data):
    store = ProjectStore(data / "projects")
    project = store.create("Strict Speech Rows")
    store.save(project)
    return project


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


def row(**extra):
    value = {"voice": "en_US-lessac-medium", "text": "hello", "speed": 1.2, "pitch": 1.0, "pause_after_ms": 220}
    value.update(extra)
    return value


def test_rest_storyboard_rejects_unknown_row_keys_without_mutation(tmp_path, monkeypatch):
    data = tmp_path / "data"
    project = create_project(data)
    monkeypatch.setattr(app_module, "store", ProjectStore(data / "projects"))
    monkeypatch.setattr(app_module, "DATA", data)
    client = TestClient(app_module.app)

    typo = client.put(f"/api/projects/{project.id}/speech/storyboard", json={"rows": [row(speedd=2.0)]})
    assert typo.status_code == 422
    assert load_speech_storyboard_rows(data, project.id) == []

    valid = client.put(f"/api/projects/{project.id}/speech/storyboard", json={"rows": [row()]})
    assert valid.status_code == 200, valid.text
    assert valid.json()["rows"] == [row()]
    assert load_speech_storyboard_rows(data, project.id) == [row()]


def test_cli_storyboard_rejects_unknown_row_keys_without_mutation(tmp_path):
    data = tmp_path / "data"
    project = create_project(data)

    typo = run_cli_raw(data, "set-speech-storyboard", project.id, "--rows-json", json.dumps([row(pause_after=220)]))
    assert typo.returncode != 0
    assert "unknown fields" in typo.stderr + typo.stdout
    assert load_speech_storyboard_rows(data, project.id) == []

    valid = run_cli(data, "set-speech-storyboard", project.id, "--rows-json", json.dumps([row()]))
    assert valid["rows"] == [row()]
    assert load_speech_storyboard_rows(data, project.id) == [row()]


@pytest.mark.asyncio
async def test_mcp_storyboard_rejects_unknown_row_keys_without_mutation(tmp_path):
    pytest.importorskip("mcp")
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    data = tmp_path / "data"
    project = create_project(data)
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(data)
    env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
    params = StdioServerParameters(command=sys.executable, args=["-m", "bdf_studio.mcp_server", "--transport", "stdio", "--legacy-tools"], env=env)
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            result = await session.call_tool("set_speech_storyboard", {"project_id": project.id, "rows": [row(speedd=2.0)]})
            assert result.isError
            assert "unknown fields" in result.content[0].text
    assert load_speech_storyboard_rows(data, project.id) == []
