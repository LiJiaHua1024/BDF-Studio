import json
import os
import subprocess
import sys

import pytest

from bdf_studio.core.models import Project, VideoClip
from bdf_studio.core.project_store import ProjectStore


def make_video_project(data):
    store = ProjectStore(data / "projects")
    project = Project(title="Video Composer Agent")
    project.video_track.clip = VideoClip(path="composer-source.mp4", start_ticks=0, duration_ticks=960, duration_seconds=2.0)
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


def test_cli_video_composer_sessions_are_readable_and_independently_creatable(tmp_path):
    data = tmp_path / "data"
    project = make_video_project(data)

    initial = run_cli(data, "get-video-composer", project.id)
    assert initial == {"sessions": []}
    created = run_cli(data, "create-video-composer-session", project.id, "--title", "trailer cue")
    assert created["title"] == "trailer cue"
    assert created["messages"] == []
    loaded = run_cli(data, "get-video-composer", project.id)
    assert [session["id"] for session in loaded["sessions"]] == [created["id"]]
    assert loaded["sessions"][0]["title"] == "trailer cue"

    empty_project = ProjectStore(data / "projects").create("no video")
    rejected = run_cli_raw(data, "create-video-composer-session", empty_project.id)
    assert rejected.returncode != 0
    assert "requires an imported video" in rejected.stderr + rejected.stdout
    assert run_cli(data, "get-video-composer", empty_project.id) == {"sessions": []}


@pytest.mark.asyncio
async def test_mcp_video_composer_sessions_are_readable_and_independently_creatable(tmp_path):
    pytest.importorskip("mcp")
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    data = tmp_path / "data"
    project = make_video_project(data)
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(data)
    env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
    params = StdioServerParameters(command=sys.executable, args=["-m", "bdf_studio.mcp_server", "--transport", "stdio", "--legacy-tools"], env=env)
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = await session.list_tools()
            by_name = {tool.name: tool for tool in tools.tools}
            assert {"get_video_composer", "create_video_composer_session"}.issubset(by_name)
            assert "session_title" in by_name["video_compose_music"].inputSchema.get("properties", {})

            initial = await session.call_tool("get_video_composer", {"project_id": project.id})
            assert json.loads(initial.content[0].text) == {"sessions": []}
            created = await session.call_tool(
                "create_video_composer_session",
                {"project_id": project.id, "title": "MCP trailer cue"},
            )
            created_payload = json.loads(created.content[0].text)
            assert created_payload["title"] == "MCP trailer cue"
            loaded = await session.call_tool("get_video_composer", {"project_id": project.id})
            sessions = json.loads(loaded.content[0].text)["sessions"]
            assert [item["id"] for item in sessions] == [created_payload["id"]]
            assert sessions[0]["messages"] == []
