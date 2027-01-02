import json
import os
import subprocess
import sys

import numpy as np
import pytest
import soundfile as sf
from fastapi.testclient import TestClient

import bdf_studio.server.app as app_module
from bdf_studio.core.editing import upsert_audio_clip
from bdf_studio.core.project_store import ProjectStore


def create_clip_fixture(data, tmp_path):
    store = ProjectStore(data / "projects")
    project = store.create("Strict Warp Payloads")
    track = project.tracks[0]
    media = tmp_path / "warp-source.wav"
    t = np.arange(24000, dtype=np.float32) / 24000
    sf.write(media, 0.2 * np.sin(2 * np.pi * 440 * t), 24000)
    clip = upsert_audio_clip(project, track.id, {"path": str(media), "start_ticks": 0, "duration_ticks": 960})
    store.save(project)
    return project, track, clip


def run_cli_raw(data, *args):
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(data)
    env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
    env["PATH"] = "/tmp/bdf-studio-ffmpeg-tool/static6:" + env.get("PATH", "")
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


def stored_clip(data, project, clip):
    stored = ProjectStore(data / "projects").get(project.id)
    return next(item for item in stored.tracks[0].clips if item.id == clip.id)


def markers(**extra):
    base = [
        {"id": "warp_start", "source_seconds": 0.0, "target_seconds": 0.0},
        {"id": "warp_end", "source_seconds": 1.0, "target_seconds": 1.0},
    ]
    base[-1].update(extra)
    return base


def test_rest_warp_markers_reject_unknown_and_duplicate_ids(tmp_path, monkeypatch):
    data = tmp_path / "data"
    project, track, clip = create_clip_fixture(data, tmp_path)
    monkeypatch.setattr(app_module, "store", ProjectStore(data / "projects"))
    monkeypatch.setattr(app_module, "UPLOADS", data / "uploads")
    client = TestClient(app_module.app)
    url = f"/api/projects/{project.id}/tracks/{track.id}/clips/{clip.id}/warp"

    typo = client.post(url, json={"markers": markers(target_tick=960)})
    assert typo.status_code == 422
    assert stored_clip(data, project, clip).warp_markers == []

    duplicate_payload = markers()
    duplicate_payload[0]["id"] = "warp_end"
    duplicate = client.post(url, json={"markers": duplicate_payload})
    assert duplicate.status_code == 422
    assert stored_clip(data, project, clip).warp_markers == []

    valid = client.post(url, json={"markers": markers(target_ticks=960)})
    assert valid.status_code == 200, valid.text
    saved = valid.json()["clip"]["warp_markers"]
    assert saved[-1]["id"] == "warp_end"
    assert saved[-1]["target_ticks"] == pytest.approx(960, abs=2)


def test_cli_warp_markers_reject_unknown_and_duplicate_ids(tmp_path):
    data = tmp_path / "data"
    project, track, clip = create_clip_fixture(data, tmp_path)
    base = ["warp-clip", project.id, track.id, clip.id, "--markers-json"]

    typo = run_cli_raw(data, *base, json.dumps(markers(target_tick=960)))
    assert typo.returncode != 0
    assert "unknown warp marker fields" in typo.stderr + typo.stdout
    assert stored_clip(data, project, clip).warp_markers == []

    duplicate_payload = markers()
    duplicate_payload[0]["id"] = "warp_end"
    duplicate = run_cli_raw(data, *base, json.dumps(duplicate_payload))
    assert duplicate.returncode != 0
    assert "duplicate warp marker id" in duplicate.stderr + duplicate.stdout
    assert stored_clip(data, project, clip).warp_markers == []

    valid = run_cli(data, *base, json.dumps(markers(target_ticks=960)))
    assert valid["clip"]["warp_markers"][-1]["target_ticks"] == pytest.approx(960, abs=2)


@pytest.mark.asyncio
async def test_mcp_warp_markers_reject_unknown_key_without_mutation(tmp_path):
    pytest.importorskip("mcp")
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    data = tmp_path / "data"
    project, track, clip = create_clip_fixture(data, tmp_path)
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(data)
    env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
    env["PATH"] = "/tmp/bdf-studio-ffmpeg-tool/static6:" + env.get("PATH", "")
    params = StdioServerParameters(command=sys.executable, args=["-m", "bdf_studio.mcp_server", "--transport", "stdio", "--legacy-tools"], env=env)
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            result = await session.call_tool(
                "warp_clip",
                {"project_id": project.id, "track_id": track.id, "clip_id": clip.id, "markers": markers(target_tick=960)},
            )
            assert result.isError
            assert "unknown warp marker fields" in result.content[0].text
    assert stored_clip(data, project, clip).warp_markers == []
