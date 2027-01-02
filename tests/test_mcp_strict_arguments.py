import json
import os
import sys

import pytest


@pytest.mark.asyncio
async def test_mcp_input_schemas_and_calls_reject_unknown_arguments(tmp_path):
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
            tools = await session.list_tools()
            schemas = {tool.name: tool.inputSchema for tool in tools.tools}
            assert schemas["list_projects"].get("additionalProperties") is False
            assert schemas["sound_generate"].get("additionalProperties") is False

            invalid = await session.call_tool("list_projects", {"projetcs": []})
            assert invalid.isError
            assert "Extra inputs are not permitted" in invalid.content[0].text

            valid = await session.call_tool("list_projects", {})
            assert not valid.isError
            assert json.loads(valid.content[0].text) == []
