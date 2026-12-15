import json
import os
import subprocess
import sys

from bdf_studio.core.project_store import ProjectStore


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


def test_cli_midi_controller_curve_roundtrip(tmp_path):
    data = tmp_path / "data"
    project = run_cli(data, "create-project", "--title", "MIDI Controller CLI")
    track = run_cli(data, "midi-clip", project["id"], "create-track", "--name", "Keys")
    clip = run_cli(data, "midi-clip", project["id"], "create", "--track", track["id"], "--start-ticks", "0", "--duration-ticks", "960")

    result = run_cli(
        data,
        "midi-clip",
        project["id"],
        "controllers",
        "--clip",
        clip["id"],
        "--controller",
        "cc11",
        "--points-json",
        '[{"tick":0,"value":20},{"tick":480,"value":97}]',
    )
    points = result["controller_curves"]["cc11"]
    assert [(point["tick"], point["value"]) for point in points] == [(0, 20), (480, 97)]

    stored = ProjectStore(data / "projects").get(project["id"])
    stored_clip = next(item for item in stored.tracks if item.id == track["id"]).midi_clips[0]
    assert [(point.tick, point.value) for point in stored_clip.controller_curves["cc11"]] == [(0, 20), (480, 97)]
