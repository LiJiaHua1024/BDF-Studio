import json
import os
import subprocess
import sys

import numpy as np
import pytest
import soundfile as sf


def write_media(root, name="take.wav"):
    root.mkdir(parents=True, exist_ok=True)
    path = root / name
    sr = 22050
    sf.write(str(path), 0.1 * np.ones(sr // 4), sr, subtype="PCM_24")
    return path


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


def test_cli_media_organization_patch_preserves_clears_and_validates(tmp_path):
    data = tmp_path / "data"
    write_media(data / "uploads")

    patched = run_cli(
        data,
        "organize-media",
        "take.wav",
        "--display-name", "Lead take",
        "--tags", "vocal, demo",
        "--folders", "sessions",
    )
    assert patched["display_name"] == "Lead take"
    assert patched["tags"] == ["vocal", "demo"]
    assert patched["folders"] == ["sessions"]

    partial = run_cli(data, "organize-media", "take.wav", "--folders", "archive, sessions")
    assert partial["tags"] == ["vocal", "demo"], "omitted tags must preserve existing labels"
    assert partial["folders"] == ["archive", "sessions"]

    cleared = run_cli(data, "organize-media", "take.wav", "--tags", "", "--display-name", "")
    assert cleared["tags"] == []
    assert "display_name" not in cleared
    assert cleared["name"] == "take.wav"
    assert cleared["folders"] == ["archive", "sessions"]

    invalid = run_cli_raw(data, "organize-media", "take.wav", "--tags", "x" * 41)
    assert invalid.returncode != 0
    assert "media tags must be at most 40 characters" in invalid.stderr + invalid.stdout
    missing = run_cli_raw(data, "organize-media", "missing.wav", "--tags", "x")
    assert missing.returncode != 0
    assert "media file not found" in missing.stderr + missing.stdout


@pytest.mark.asyncio
async def test_mcp_media_organization_patch_roundtrip(tmp_path):
    pytest.importorskip("mcp")
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    data = tmp_path / "data"
    write_media(data / "uploads")
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(data)
    env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
    params = StdioServerParameters(command=sys.executable, args=["-m", "bdf_studio.mcp_server", "--transport", "stdio", "--legacy-tools"], env=env)
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = await session.list_tools()
            assert "update_media_organization" in {tool.name for tool in tools.tools}
            result = await session.call_tool(
                "update_media_organization",
                {"media_name": "take.wav", "display_name": "MCP take", "tags": ["agent", "audio"], "folders": ["library"]},
            )
            payload = json.loads(result.content[0].text)
            assert payload["display_name"] == "MCP take"
            assert payload["tags"] == ["agent", "audio"]
            assert payload["folders"] == ["library"]
            listed = await session.call_tool("list_media_files", {})
            entries = json.loads(listed.content[0].text)
            assert entries[0]["tags"] == ["agent", "audio"]
