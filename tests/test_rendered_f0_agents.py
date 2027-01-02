import json
import os
import subprocess
import sys

import numpy as np
import pytest
import soundfile as sf

from bdf_studio.core.diagnostics import write_f0_json
from bdf_studio.core.models import Note
from bdf_studio.core.project_store import ProjectStore
from bdf_studio.core.render_fingerprint import vocal_render_input_hash


def create_fresh_render(data):
    store = ProjectStore(data / "projects")
    project = store.create("F0 Agent")
    track = project.tracks[0]
    track.language = "en"
    track.notes.clear()
    track.add_note(Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="hello"))
    render_dir = data / "renders" / project.id / "job_test"
    render_dir.mkdir(parents=True)
    wav = render_dir / "vocal.wav"
    sf.write(str(wav), np.zeros(2400, dtype=np.float32), 24000)
    write_f0_json(render_dir / "f0.json", [0.0, 0.01, 0.02], [261.63, None, 262.0])
    track.render_path = str(wav)
    track.render_revision = 1
    track.render_fingerprint = vocal_render_input_hash(project, track)
    store.save(project)
    return project, track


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


def test_cli_rendered_f0_reads_fresh_cache_and_rejects_stale_render(tmp_path):
    data = tmp_path / "data"
    project, track = create_fresh_render(data)

    payload = run_cli(data, "get-rendered-f0", project.id, track.id)
    assert payload["source"] == "fresh-rendered-f0"
    assert payload["frame_ms"] == 10.0
    assert payload["times"] == [0.0, 0.01, 0.02]
    assert payload["f0_hz"] == [261.63, None, 262.0]

    stale = ProjectStore(data / "projects").get(project.id)
    stale.tracks[0].notes[0].pitch = 61
    ProjectStore(data / "projects").save(stale)
    rejected = run_cli_raw(data, "get-rendered-f0", project.id, track.id)
    assert rejected.returncode != 0
    assert "vocal render is stale" in rejected.stderr + rejected.stdout


@pytest.mark.asyncio
async def test_mcp_rendered_f0_roundtrip(tmp_path):
    pytest.importorskip("mcp")
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    data = tmp_path / "data"
    project, track = create_fresh_render(data)
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(data)
    env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
    params = StdioServerParameters(command=sys.executable, args=["-m", "bdf_studio.mcp_server", "--transport", "stdio", "--legacy-tools"], env=env)
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = await session.list_tools()
            assert "get_rendered_f0" in {tool.name for tool in tools.tools}
            result = await session.call_tool("get_rendered_f0", {"project_id": project.id, "track_id": track.id})
            payload = json.loads(result.content[0].text)
            assert payload["source"] == "fresh-rendered-f0"
            assert payload["f0_hz"] == [261.63, None, 262.0]
