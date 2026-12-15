import json
import os
import subprocess
import sys


def run_cli(tmp_path, *args):
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(tmp_path)
    env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
    result = subprocess.run(
        [sys.executable, "-m", "bdf_studio.cli", *args],
        cwd=os.getcwd(),
        env=env,
        encoding="utf-8",
        capture_output=True,
        timeout=20,
    )
    assert result.returncode == 0, result.stderr + result.stdout
    return json.loads(result.stdout)


def test_cli_lists_and_reads_existing_projects_without_mutation(tmp_path):
    created = run_cli(tmp_path, "create-project", "--title", "CLI inspect target")
    before_updated = created["updated_at"]

    projects = run_cli(tmp_path, "list-projects")
    match = next((item for item in projects if item["id"] == created["id"]), None)
    assert match is not None
    assert match["title"] == "CLI inspect target"
    assert match["track_count"] == 1
    assert match["tags"] == [] and match["folders"] == []

    fetched = run_cli(tmp_path, "get-project", created["id"])
    assert fetched["id"] == created["id"]
    assert fetched["title"] == "CLI inspect target"
    assert fetched["tracks"][0]["name"] == "Lead Vocal"
    assert fetched["updated_at"] == before_updated, "read-only inspection must not touch the project"
