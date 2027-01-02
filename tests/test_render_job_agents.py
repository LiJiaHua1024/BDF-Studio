import json
import os
import subprocess
import sys

import pytest


def run_cli_raw(tmp_path, *args):
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(tmp_path)
    env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
    return subprocess.run(
        [sys.executable, "-m", "bdf_studio.cli", *args],
        cwd=os.getcwd(),
        env=env,
        encoding="utf-8",
        capture_output=True,
        timeout=30,
    )


def run_cli(tmp_path, *args):
    result = run_cli_raw(tmp_path, *args)
    assert result.returncode == 0, result.stderr + result.stdout
    return json.loads(result.stdout)


def test_cli_lists_and_reads_render_jobs_from_durable_ledger(tmp_path):
    project = run_cli(tmp_path, "create-project", "--title", "CLI job inspection")
    created = run_cli(tmp_path, "text2music", project["id"], "--caption", "short inspection cue", "--duration", "1", "--start-ticks", "480")
    assert created["status"] == "completed"

    jobs = run_cli(tmp_path, "list-render-jobs")
    assert jobs[0]["id"] == created["id"]
    assert jobs[0]["project_id"] == project["id"]
    assert jobs[0]["mode"] == "text2music"
    assert jobs[0]["status"] == "completed"

    fetched = run_cli(tmp_path, "get-render-job", created["id"])
    assert fetched["id"] == created["id"]
    assert fetched["arrangement_start_ticks"] == 480
    assert fetched["output_path"] == created["output_path"]

    missing = run_cli_raw(tmp_path, "get-render-job", "missing-job")
    assert missing.returncode != 0
    assert "render job not found" in missing.stderr + missing.stdout


@pytest.mark.asyncio
async def test_mcp_render_job_inspection_sees_sibling_process_ledger_updates(tmp_path):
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
            names = {tool.name for tool in tools.tools}
            assert {"list_render_jobs", "get_render_job"}.issubset(names)

            created_project = await session.call_tool("create_project", {"title": "MCP job inspection"})
            project = json.loads(created_project.content[0].text)
            external = run_cli(tmp_path, "text2music", project["id"], "--caption", "external sibling cue", "--duration", "1", "--start-ticks", "960")

            jobs_result = await session.call_tool("list_render_jobs", {})
            jobs = json.loads(jobs_result.content[0].text)
            assert jobs[0]["id"] == external["id"], "long-running MCP process must reread the shared job ledger"
            assert jobs[0]["status"] == "completed"

            fetched_result = await session.call_tool("get_render_job", {"job_id": external["id"]})
            fetched = json.loads(fetched_result.content[0].text)
            assert fetched["id"] == external["id"]
            assert fetched["arrangement_start_ticks"] == 960

            missing = await session.call_tool("get_render_job", {"job_id": "missing-job"})
            assert missing.isError is True
            assert "render job not found" in missing.content[0].text
