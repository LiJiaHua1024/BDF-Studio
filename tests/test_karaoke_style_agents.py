import json
import os
import subprocess
import sys

import pytest

from bdf_studio.core.project_store import ProjectStore


def create_project(data, title="Karaoke Agent"):
    return ProjectStore(data / "projects").create(title)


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


def test_cli_karaoke_style_patch_roundtrip_and_rejects_invalid_input(tmp_path):
    data = tmp_path / "data"
    project = create_project(data)
    patch = {
        "scene_template": "vertical-karaoke",
        "aspect_ratio": "9:16",
        "font_size": 72,
        "lyric_position": "center",
        "background_effect": "stage_pulse",
        "visualizer": "spectrum",
        "visualizer_opacity": 0.7,
    }
    result = run_cli(data, "set-karaoke-style", project.id, "--style-json", json.dumps(patch))
    assert result["karaoke_style"]["scene_template"] == "vertical-karaoke"
    assert result["karaoke_style"]["font_size"] == 72
    assert result["effective_style"]["aspect_ratio"] == "9:16"
    assert result["effective_style"]["visualizer"] == "spectrum"
    persisted = ProjectStore(data / "projects").get(project.id)
    assert persisted.metadata["karaoke_style"]["lyric_position"] == "center"

    before = dict(persisted.metadata["karaoke_style"])
    unknown = run_cli_raw(data, "set-karaoke-style", project.id, "--style-json", json.dumps({"typo_field": True}))
    assert unknown.returncode != 0
    assert "unknown karaoke style field" in unknown.stderr + unknown.stdout
    invalid = run_cli_raw(data, "set-karaoke-style", project.id, "--style-json", json.dumps({"font_size": 999}))
    assert invalid.returncode != 0
    assert "font_size" in invalid.stderr + invalid.stdout
    assert ProjectStore(data / "projects").get(project.id).metadata["karaoke_style"] == before


@pytest.mark.asyncio
async def test_mcp_karaoke_style_patch_roundtrip(tmp_path):
    pytest.importorskip("mcp")
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    data = tmp_path / "data"
    project = create_project(data)
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(data)
    env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
    params = StdioServerParameters(command=sys.executable, args=["-m", "bdf_studio.mcp_server", "--transport", "stdio"], env=env)
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = await session.list_tools()
            assert "set_karaoke_style" in {tool.name for tool in tools.tools}
            result = await session.call_tool(
                "set_karaoke_style",
                {"project_id": project.id, "style": {"scene_template": "vinyl-spectrum", "background_effect": "vinyl", "show_brand": False}},
            )
            payload = json.loads(result.content[0].text)
            assert payload["karaoke_style"]["scene_template"] == "vinyl-spectrum"
            assert payload["karaoke_style"]["show_brand"] is False
            assert payload["effective_style"]["background_effect"] == "vinyl"
            readback = await session.call_tool("get_project", {"project_id": project.id})
            stored = json.loads(readback.content[0].text)
            assert stored["metadata"]["karaoke_style"]["background_effect"] == "vinyl"
