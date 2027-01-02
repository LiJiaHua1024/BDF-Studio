import json
import os
import subprocess
import sys

import pytest
from fastapi.testclient import TestClient

import bdf_studio.server.app as app_module
from bdf_studio.core.midi_clips import create_midi_clip, create_midi_track
from bdf_studio.core.project_store import ProjectStore


def create_midi_fixture(data):
    store = ProjectStore(data / "projects")
    project = store.create("Strict MIDI Payloads")
    track = create_midi_track(project, "Keys")
    clip = create_midi_clip(project, track.id, 0, 960, "Clip")
    store.save(project)
    return project, track, clip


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


def stored_clip(data, project, clip):
    stored = ProjectStore(data / "projects").get(project.id)
    return next(item for track in stored.tracks for item in track.midi_clips if item.id == clip.id)


def test_rest_midi_note_replacement_rejects_unknown_and_duplicate_ids(tmp_path, monkeypatch):
    data = tmp_path / "data"
    project, _track, clip = create_midi_fixture(data)
    monkeypatch.setattr(app_module, "store", ProjectStore(data / "projects"))
    client = TestClient(app_module.app)
    url = f"/api/projects/{project.id}/midi-clips/{clip.id}/notes"

    typo = client.put(url, json={"notes": [{"start_ticks": 0, "duration_ticks": 480, "pitch": 60, "velocityy": 100}]})
    assert typo.status_code == 422
    assert stored_clip(data, project, clip).notes == []

    duplicate = client.put(url, json={"notes": [
        {"id": "midinote_same", "start_ticks": 0, "duration_ticks": 240, "pitch": 60},
        {"id": "midinote_same", "start_ticks": 240, "duration_ticks": 240, "pitch": 64},
    ]})
    assert duplicate.status_code == 422
    assert stored_clip(data, project, clip).notes == []

    valid = client.put(url, json={"notes": [{"id": "midinote_stable", "start_ticks": 0, "duration_ticks": 480, "pitch": 60, "velocity": 100, "articulation": "legato"}]})
    assert valid.status_code == 200, valid.text
    note = valid.json()["clip"]["notes"][0]
    assert note["id"] == "midinote_stable"
    assert note["velocity"] == 100
    assert note["articulation"] == "legato"


def test_cli_midi_controller_replacement_rejects_unknown_and_duplicate_ids(tmp_path):
    data = tmp_path / "data"
    project, _track, clip = create_midi_fixture(data)
    base = ["midi-clip", project.id, "controllers", "--clip", clip.id, "--controller", "cc11"]

    typo = run_cli_raw(data, *base, "--points-json", '[{"tick":0,"value":20,"curve":"linear"}]')
    assert typo.returncode != 0
    assert "unknown MIDI controller point fields" in typo.stderr + typo.stdout
    assert "cc11" not in stored_clip(data, project, clip).controller_curves

    duplicate = run_cli_raw(data, *base, "--points-json", '[{"id":"midicc_same","tick":0,"value":20},{"id":"midicc_same","tick":240,"value":90}]')
    assert duplicate.returncode != 0
    assert "duplicate MIDI controller point id" in duplicate.stderr + duplicate.stdout
    assert "cc11" not in stored_clip(data, project, clip).controller_curves

    valid = run_cli(data, *base, "--points-json", '[{"id":"midicc_stable","tick":0,"value":20},{"tick":240,"value":90}]')
    assert [(point["tick"], point["value"]) for point in valid["controller_curves"]["cc11"]] == [(0, 20), (240, 90)]
    assert valid["controller_curves"]["cc11"][0]["id"] == "midicc_stable"


@pytest.mark.asyncio
async def test_mcp_midi_note_replacement_rejects_unknown_key_without_mutation(tmp_path):
    pytest.importorskip("mcp")
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    data = tmp_path / "data"
    project, _track, clip = create_midi_fixture(data)
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(data)
    env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
    params = StdioServerParameters(command=sys.executable, args=["-m", "bdf_studio.mcp_server", "--transport", "stdio", "--legacy-tools"], env=env)
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            result = await session.call_tool(
                "edit_midi_clip",
                {
                    "project_id": project.id,
                    "operation": "notes",
                    "clip_id": clip.id,
                    "notes": [{"start_ticks": 0, "duration_ticks": 480, "pitch": 60, "velocityy": 100}],
                },
            )
            assert result.isError
            assert "unknown MIDI note fields" in result.content[0].text
    assert stored_clip(data, project, clip).notes == []
