import json
import os
import subprocess
import sys

import pytest

from bdf_studio.core.project_store import ProjectStore


def create_project(data):
    return ProjectStore(data / "projects").create("Loop Agent")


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


def test_cli_playback_loop_set_toggle_clear_and_invalid_nonmutation(tmp_path):
    data = tmp_path / "data"
    project = create_project(data)

    created = run_cli(data, "set-playback-loop", project.id, "--start-ticks", "480", "--end-ticks", "1440", "--disabled")
    assert created["playback_loop"] == {"start": 480, "end": 1440, "enabled": False}
    toggled = run_cli(data, "set-playback-loop", project.id, "--enabled")
    assert toggled["playback_loop"]["enabled"] is True
    assert toggled["playback_loop"]["start"] == 480

    before = dict(ProjectStore(data / "projects").get(project.id).metadata["playback_loop"])
    reversed_range = run_cli_raw(data, "set-playback-loop", project.id, "--start-ticks", "1440", "--end-ticks", "480")
    assert reversed_range.returncode != 0
    assert "end_ticks must be greater than start_ticks" in reversed_range.stderr + reversed_range.stdout
    conflict = run_cli_raw(data, "set-playback-loop", project.id, "--clear", "--start-ticks", "0")
    assert conflict.returncode != 0
    assert "cannot combine" in conflict.stderr + conflict.stdout
    assert ProjectStore(data / "projects").get(project.id).metadata["playback_loop"] == before

    cleared = run_cli(data, "set-playback-loop", project.id, "--clear")
    assert cleared["playback_loop"] is None
    assert "playback_loop" not in ProjectStore(data / "projects").get(project.id).metadata


@pytest.mark.asyncio
async def test_mcp_playback_loop_roundtrip(tmp_path):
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
            tools = await session.list_tools()
            assert "set_playback_loop" in {tool.name for tool in tools.tools}
            result = await session.call_tool(
                "set_playback_loop",
                {"project_id": project.id, "start_ticks": 0, "end_ticks": 960, "enabled": True},
            )
            payload = json.loads(result.content[0].text)
            assert payload["playback_loop"] == {"start": 0, "end": 960, "enabled": True}
            readback = await session.call_tool("get_project", {"project_id": project.id})
            stored = json.loads(readback.content[0].text)
            assert stored["metadata"]["playback_loop"]["end"] == 960
