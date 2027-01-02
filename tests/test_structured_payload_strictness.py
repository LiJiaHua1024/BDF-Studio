import json
import os
import subprocess
import sys

import numpy as np
import pytest
import soundfile as sf

from bdf_studio.core.project_store import ProjectStore


def create_project(data):
    store = ProjectStore(data / "projects")
    project = store.create("Strict Structured Payloads")
    track = project.tracks[0]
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


def stored_project(data, project):
    return ProjectStore(data / "projects").get(project.id)


def test_expression_and_tempo_payloads_reject_unknown_keys_without_mutation(tmp_path):
    data = tmp_path / "data"
    project, track = create_project(data)

    expression = run_cli_raw(data, "set-expression", project.id, track.id, "dynamic", '[{"ticks":0,"value":0.5,"voicing":true}]')
    assert expression.returncode != 0
    assert "unknown automation point fields" in expression.stderr + expression.stdout
    assert stored_project(data, project).tracks[0].automation.dynamic == []

    tempo = run_cli_raw(data, "set-tempo", project.id, "--points-json", '[{"ticks":960,"bpm":90,"curvee":"linear"}]')
    assert tempo.returncode != 0
    assert "unknown tempo point fields" in tempo.stderr + tempo.stdout
    assert [point.model_dump(mode="json") for point in stored_project(data, project).tempo_map] == [{"ticks": 0, "bpm": 120.0, "curve": "step", "curve_mid_bpm": None}]

    valid_expression = run_cli(data, "set-expression", project.id, track.id, "dynamic", '[{"ticks":0,"value":0.5,"curve":"step"}]')
    assert valid_expression[0]["curve"] == "step"
    valid_tempo = run_cli(data, "set-tempo", project.id, "--points-json", '[{"ticks":960,"bpm":90,"curve":"linear"}]')
    assert valid_tempo["tempo_map"][0]["curve"] == "linear"


def test_breath_and_audio_clip_payloads_reject_unknown_and_identity_fields(tmp_path):
    data = tmp_path / "data"
    project, track = create_project(data)

    breath = run_cli_raw(data, "upsert-breath", project.id, track.id, '{"start_ticks":0,"duration_ticks":120,"intensit":1.5}')
    assert breath.returncode != 0
    assert "unknown breath fields" in breath.stderr + breath.stdout
    assert stored_project(data, project).tracks[0].breaths == []

    media = tmp_path / "clip.wav"
    sf.write(media, np.zeros(2400, dtype=np.float32), 24000)
    typo_clip = run_cli_raw(data, "upsert-clip", project.id, track.id, json.dumps({"path": str(media), "start_ticks": 0, "duration_ticks": 480, "gain": -3}))
    assert typo_clip.returncode != 0
    assert "unknown audio clip fields" in typo_clip.stderr + typo_clip.stdout
    assert stored_project(data, project).tracks[0].clips == []

    forged_clip = run_cli_raw(data, "upsert-clip", project.id, track.id, json.dumps({"id": "clip_forged", "path": str(media), "start_ticks": 0, "duration_ticks": 480}))
    assert forged_clip.returncode != 0
    assert "server-owned audio clip id" in forged_clip.stderr + forged_clip.stdout
    assert stored_project(data, project).tracks[0].clips == []

    valid_breath = run_cli(data, "upsert-breath", project.id, track.id, '{"start_ticks":0,"duration_ticks":120,"intensity":1.5}')
    assert valid_breath["intensity"] == 1.5
    valid_clip = run_cli(data, "upsert-clip", project.id, track.id, json.dumps({"path": str(media), "start_ticks": 0, "duration_ticks": 480, "gain_db": -3}))
    assert valid_clip["gain_db"] == -3
    assert valid_clip["id"] != "clip_forged"


@pytest.mark.asyncio
async def test_mcp_audio_clip_payload_rejects_unknown_key_without_mutation(tmp_path):
    pytest.importorskip("mcp")
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    data = tmp_path / "data"
    project, track = create_project(data)
    media = tmp_path / "agent_clip.wav"
    sf.write(media, np.zeros(2400, dtype=np.float32), 24000)
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(data)
    env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
    params = StdioServerParameters(command=sys.executable, args=["-m", "bdf_studio.mcp_server", "--transport", "stdio", "--legacy-tools"], env=env)
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            result = await session.call_tool(
                "upsert_audio_clip",
                {"project_id": project.id, "track_id": track.id, "clip": {"path": str(media), "start_ticks": 0, "duration_ticks": 480, "gain": -3}},
            )
            assert result.isError
            assert "unknown audio clip fields" in result.content[0].text
    assert stored_project(data, project).tracks[0].clips == []
