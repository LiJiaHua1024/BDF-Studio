import json
import os
import sys

import pytest


@pytest.mark.asyncio
async def test_mcp_add_track_accepts_validated_track_type(tmp_path):
    pytest.importorskip("mcp")
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(tmp_path)
    env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
    params = StdioServerParameters(command=sys.executable, args=["-m", "bdf_studio.mcp_server", "--transport", "stdio", "--legacy-tools"], env=env)
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            created = await session.call_tool("create_project", {"title": "MCP typed tracks"})
            project = json.loads(created.content[0].text)

            audio = await session.call_tool("add_track", {"project_id": project["id"], "name": "Audio bed", "track_type": "audio"})
            assert audio.isError is False
            audio_payload = json.loads(audio.content[0].text)
            assert audio_payload["type"] == "audio"

            midi = await session.call_tool("add_track", {"project_id": project["id"], "name": "Typed MIDI", "track_type": "midi"})
            assert midi.isError is False
            assert json.loads(midi.content[0].text)["type"] == "midi"

            before = await session.call_tool("get_project", {"project_id": project["id"]})
            before_count = len(json.loads(before.content[0].text)["tracks"])
            invalid = await session.call_tool("add_track", {"project_id": project["id"], "name": "bad", "track_type": "orchestral"})
            assert invalid.isError is True
            assert "unsupported track type" in invalid.content[0].text
            after = await session.call_tool("get_project", {"project_id": project["id"]})
            after_project = json.loads(after.content[0].text)
            assert len(after_project["tracks"]) == before_count
            assert [track["type"] for track in after_project["tracks"][-2:]] == ["audio", "midi"]
