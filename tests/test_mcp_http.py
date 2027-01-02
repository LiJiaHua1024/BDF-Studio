import asyncio
import os
import socket
import subprocess
import sys
import time

import httpx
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
    stderr_path = tmp_path / "mcp_http.stderr.log"
    stderr_file = stderr_path.open("w", encoding="utf-8", errors="replace")
    proc = subprocess.Popen(
        [sys.executable, "-m", "bdf_studio.mcp_server", "--transport", "streamable-http", "--port", str(port), "--legacy-tools"],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=stderr_file,
        **popen_kwargs(),
    )
    try:
        deadline = time.time() + 45
        last_error: Exception | None = None
        while time.time() < deadline:
            if proc.poll() is not None:
                stderr_file.flush()
                stderr = stderr_path.read_text(encoding="utf-8", errors="replace")
                raise AssertionError(
                    f"MCP streamable HTTP exited early ({proc.returncode}): {stderr[-1200:]}"
                )
            try:
                async with streamablehttp_client(
                    f"http://127.0.0.1:{port}/mcp",
                    timeout=5.0,
                    sse_read_timeout=10.0,
                ) as (read, write, _):
                    async with ClientSession(read, write) as session:
                        await session.initialize()
                        tools = await session.list_tools()
                        assert {"render_vocal", "add_layer_candidates", "commit_add_layer_candidate"}.issubset({tool.name for tool in tools.tools})
                        return
            except Exception as exc:
                last_error = exc
                await asyncio.sleep(0.25)
        terminate_process_tree(proc)
        stderr_file.flush()
        stderr = stderr_path.read_text(encoding="utf-8", errors="replace")
        raise AssertionError(
            f"MCP streamable HTTP did not become ready within 45s: {last_error}\n{stderr[-1200:]}"
        )
    finally:
        terminate_process_tree(proc)
        if not stderr_file.closed:
            stderr_file.close()


@pytest.mark.asyncio
async def test_mcp_streamable_http_requires_configured_token(tmp_path):
    pytest.importorskip("mcp")
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client

    token = "test-token-0123456789"
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(tmp_path)
    env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
    env["BDF_STUDIO_API_TOKEN"] = token
    port = _free_port()
    url = f"http://127.0.0.1:{port}/mcp"
    stderr_path = tmp_path / "mcp_http_auth.stderr.log"
    stderr_file = stderr_path.open("w", encoding="utf-8", errors="replace")
    proc = subprocess.Popen(
        [sys.executable, "-m", "bdf_studio.mcp_server", "--transport", "streamable-http", "--port", str(port)],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=stderr_file,
        **popen_kwargs(),
    )
    try:
        body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
        deadline = time.time() + 45
        async with httpx.AsyncClient(timeout=5.0, trust_env=False) as client:
            while True:
                if proc.poll() is not None or time.time() > deadline:
                    stderr_file.flush()
                    stderr = stderr_path.read_text(encoding="utf-8", errors="replace")
                    raise AssertionError(f"MCP streamable HTTP did not become ready: {stderr[-1200:]}")
                try:
                    anonymous = await client.post(url, json=body)
                    break
                except httpx.TransportError:
                    await asyncio.sleep(0.25)
            assert anonymous.status_code == 401
            for headers in (
                {"Authorization": "Bearer wrong-token"},
                {"X-BDF-Studio-Token": "wrong-token"},
                {"Authorization": token},
            ):
                assert (await client.post(url, json=body, headers=headers)).status_code == 401
        for headers in ({"Authorization": f"Bearer {token}"}, {"X-BDF-Studio-Token": token}):
            async with streamablehttp_client(url, headers=headers, timeout=5.0, sse_read_timeout=10.0) as (
                read,
                write,
                _,
            ):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    assert (await session.list_tools()).tools
    finally:
        terminate_process_tree(proc)
        if not stderr_file.closed:
            stderr_file.close()
