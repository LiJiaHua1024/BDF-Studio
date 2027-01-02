"""CLI and MCP agents patch the lyric-video (MV) scene through the same validated path."""
import json
import os
import subprocess
import sys

import pytest

from bdf_studio.core.project_store import ProjectStore


def create_project(data, title="MV Agent"):
    return ProjectStore(data / "projects").create(title)


def cli_env(data, **extra):
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(data)
    env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
    env.update(extra)
    return env


def run_cli_raw(data, *args, **extra_env):
    return subprocess.run(
        [sys.executable, "-m", "bdf_studio.cli", *args],
        cwd=os.getcwd(),
        env=cli_env(data, **extra_env),
        encoding="utf-8",
        capture_output=True,
        timeout=60,
    )


def run_cli(data, *args):
    result = run_cli_raw(data, *args)
    assert result.returncode == 0, result.stderr + result.stdout
    return json.loads(result.stdout)


def test_cli_mv_style_patch_roundtrip_and_rejects_invalid_input(tmp_path):
    data = tmp_path / "data"
    project = create_project(data)
    patch = {"archetype": "vinyl", "aspect": "1:1", "seed": 42, "palette": "custom", "colors": ["#AABBCC"]}
    result = run_cli(data, "set-mv-style", project.id, "--style-json", json.dumps(patch))
    assert result["project"] == project.id
    assert result["mv"]["archetype"] == "vinyl"
    assert result["mv"]["colors"] == ["#aabbcc"]
    persisted = ProjectStore(data / "projects").get(project.id)
    assert persisted.metadata["mv"]["aspect"] == "1:1"
    assert persisted.metadata["mv"]["seed"] == 42

    # A second patch merges into the stored scene instead of resetting it.
    result = run_cli(data, "set-mv-style", project.id, "--style-json", json.dumps({"intensity": "stage"}))
    assert result["mv"]["archetype"] == "vinyl"
    assert result["mv"]["intensity"] == "stage"

    before = dict(ProjectStore(data / "projects").get(project.id).metadata["mv"])
    for bad in ({"typo_field": True}, {"archetype": "karaoke"}, {"colors": ["red"]}):
        rejected = run_cli_raw(data, "set-mv-style", project.id, "--style-json", json.dumps(bad))
        assert rejected.returncode != 0, bad
        assert "invalid MV scene" in rejected.stderr + rejected.stdout
    assert ProjectStore(data / "projects").get(project.id).metadata["mv"] == before


def test_cli_karaoke_style_command_is_retired(tmp_path):
    data = tmp_path / "data"
    project = create_project(data)
    result = run_cli_raw(data, "set-karaoke-style", project.id, "--style-json", "{}")
    assert result.returncode != 0


def test_cli_mv_still_reports_missing_renderer_page(tmp_path):
    data = tmp_path / "data"
    project = create_project(data)
    empty_dist = tmp_path / "empty-dist"
    empty_dist.mkdir()
    result = run_cli_raw(
        data, "mv-still", project.id, "--at", "0.5", "--output-dir", str(tmp_path / "stills"),
        BDF_STUDIO_FRONTEND_DIST=str(empty_dist),
    )
    assert result.returncode != 0
    assert "mv-render.html" in result.stderr + result.stdout


@pytest.mark.asyncio
async def test_mcp_mv_style_patch_roundtrip(tmp_path):
    pytest.importorskip("mcp")
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    data = tmp_path / "data"
    project = create_project(data)
    params = StdioServerParameters(command=sys.executable, args=["-m", "bdf_studio.mcp_server", "--transport", "stdio", "--legacy-tools"], env=cli_env(data))
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = {tool.name for tool in (await session.list_tools()).tools}
            assert {"set_mv_style", "render_mv_still"} <= tools
            assert "set_karaoke_style" not in tools
            result = await session.call_tool(
                "set_mv_style",
                {"project_id": project.id, "style": {"archetype": "portrait", "aspect": "9:16", "show_title": False}},
            )
            payload = json.loads(result.content[0].text)
            assert payload["mv"]["archetype"] == "portrait"
            assert payload["mv"]["show_title"] is False
            readback = await session.call_tool("get_project", {"project_id": project.id})
            stored = json.loads(readback.content[0].text)
            assert stored["metadata"]["mv"]["aspect"] == "9:16"
