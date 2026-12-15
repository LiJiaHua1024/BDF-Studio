import asyncio
import os
import socket
import subprocess
import sys
import time

import pytest

from bdf_studio.engines.processes import popen_kwargs, terminate_process_tree


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@pytest.mark.asyncio
async def test_mcp_streamable_http_lists_tools(tmp_path):
    pytest.importorskip("mcp")
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client

    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(tmp_path)
    env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
    port = _free_port()
    proc = subprocess.Popen(
        [sys.executable, "-m", "bdf_studio.mcp_server", "--transport", "streamable-http", "--port", str(port)],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        **popen_kwargs(),
    )
    try:
        deadline = time.time() + 30
        last_error: Exception | None = None
        tcp_ready = False
        while time.time() < deadline:
            if proc.poll() is not None:
                stderr = proc.stderr.read() if proc.stderr else ""
                raise AssertionError(
                    f"MCP streamable HTTP exited early ({proc.returncode}): {stderr[-1200:]}"
                )
            if not tcp_ready:
                try:
                    with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                        tcp_ready = True
                except OSError as exc:
                    last_error = exc
                    await asyncio.sleep(0.2)
                    continue
            try:
                async with streamablehttp_client(f"http://127.0.0.1:{port}/mcp") as (read, write, _):
                    async with ClientSession(read, write) as session:
                        await session.initialize()
                        tools = await session.list_tools()
                        assert {"render_vocal", "add_layer_candidates", "commit_add_layer_candidate"}.issubset({tool.name for tool in tools.tools})
                        return
            except Exception as exc:
                last_error = exc
                await asyncio.sleep(0.2)
        terminate_process_tree(proc)
        stderr = proc.stderr.read() if proc.stderr else ""
        raise AssertionError(
            f"MCP streamable HTTP did not become ready within 30s: {last_error}\n{stderr[-1200:]}"
        )
    finally:
        terminate_process_tree(proc)
        if proc.stderr and not proc.stderr.closed:
            proc.stderr.close()
