import json
import os
import subprocess
import sys

import pytest
from fastapi.testclient import TestClient

import bdf_studio.server.app as app_module
from bdf_studio.core.project_store import ProjectStore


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


def test_rest_harmony_catalog_includes_modes_and_scale_types(tmp_path, monkeypatch):
    data = tmp_path / "data"
    monkeypatch.setattr(app_module, "store", ProjectStore(data / "projects"))
    client = TestClient(app_module.app)
    result = client.get("/api/harmony-modes")
    assert result.status_code == 200
    payload = result.json()
    assert "third_up" in payload["supported"]
    assert "major" in payload["scale_types"]
    assert "minor_pentatonic" in payload["scale_types"]


def test_cli_harmony_catalog_is_available(tmp_path):
    data = tmp_path / "data"
    result = run_cli_raw(data, "harmony-modes")
    assert result.returncode == 0, result.stderr + result.stdout
    payload = json.loads(result.stdout)
    assert "third_up" in payload["supported"]
    assert "major" in payload["scale_types"]


@pytest.mark.asyncio
async def test_mcp_harmony_catalog_tool_is_available(tmp_path):
    pytest.importorskip("mcp")
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    data = tmp_path / "data"
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(data)
    env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
    params = StdioServerParameters(command=sys.executable, args=["-m", "bdf_studio.mcp_server", "--transport", "stdio", "--legacy-tools"], env=env)
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = await session.list_tools()
            assert "list_harmony_modes" in {tool.name for tool in tools.tools}
            result = await session.call_tool("list_harmony_modes", {})
            assert not result.isError
            payload = json.loads(result.content[0].text)
            assert "third_up" in payload["supported"]
            assert "major" in payload["scale_types"]


def test_invalid_harmony_scale_error_names_legal_choices():
    import tempfile
    from pathlib import Path

    from bdf_studio.core.harmony import create_harmony_track
    from bdf_studio.core.models import Note
    from bdf_studio.core.project_store import ProjectStore

    with tempfile.TemporaryDirectory() as raw:
        store = ProjectStore(Path(raw) / "projects")
        project = store.create("Harmony errors")
        track = project.tracks[0]
        track.notes.append(Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="la"))
        with pytest.raises(ValueError, match="choose one of"):
            create_harmony_track(project, track.id, "third_up", scale_type="blues-scale")
