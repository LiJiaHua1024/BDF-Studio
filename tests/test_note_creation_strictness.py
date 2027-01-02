import json
import os
import subprocess
import sys

import pytest
from fastapi.testclient import TestClient

import bdf_studio.server.app as app_module
from bdf_studio.core.project_store import ProjectStore


def create_project(data):
    store = ProjectStore(data / "projects")
    project = store.create("Strict Note Creation")
    track = project.tracks[0]
    track.language = "en"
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


def stored_notes(data, project):
    return ProjectStore(data / "projects").get(project.id).tracks[0].notes


def test_cli_batch_note_creation_rejects_unknown_and_identity_fields(tmp_path):
    data = tmp_path / "data"
    project, track = create_project(data)

    typo = run_cli_raw(data, "batch-add-notes", project.id, track.id, '[{"start_ticks":0,"duration_ticks":480,"pitch":60,"lyrics":"hey"}]')
    assert typo.returncode != 0
    assert "unknown note field" in typo.stderr + typo.stdout
    assert stored_notes(data, project) == []

    forged = run_cli_raw(data, "batch-add-notes", project.id, track.id, '[{"id":"note_forged","start_ticks":0,"duration_ticks":480,"pitch":60,"lyric":"hey"}]')
    assert forged.returncode != 0
    assert "server-minted note id" in forged.stderr + forged.stdout
    assert stored_notes(data, project) == []

    valid = run_cli(data, "batch-add-notes", project.id, track.id, '[{"start_ticks":0,"duration_ticks":480,"pitch":60,"lyric":"hey","velocity":88}]')
    assert valid[0]["lyric"] == "hey"
    assert valid[0]["velocity"] == 88
    assert valid[0]["id"] != "note_forged"
    assert stored_notes(data, project)[0].lyric == "hey"


@pytest.mark.asyncio
async def test_mcp_batch_note_creation_rejects_unknown_fields_without_mutation(tmp_path):
    pytest.importorskip("mcp")
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    data = tmp_path / "data"
    project, track = create_project(data)
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(data)
    env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
    params = StdioServerParameters(command=sys.executable, args=["-m", "bdf_studio.mcp_server", "--transport", "stdio", "--legacy-tools"], env=env)
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            result = await session.call_tool(
                "batch_add_notes",
                {"project_id": project.id, "track_id": track.id, "notes": [{"start_ticks": 0, "duration_ticks": 480, "pitch": 60, "lyrics": "hey"}]},
            )
            assert result.isError
            assert "unknown note field" in result.content[0].text
    assert stored_notes(data, project) == []


def test_rest_note_creation_rejects_unknown_fields(tmp_path, monkeypatch):
    data = tmp_path / "data"
    project, track = create_project(data)
    monkeypatch.setattr(app_module, "store", ProjectStore(data / "projects"))
    client = TestClient(app_module.app)

    response = client.post(
        f"/api/projects/{project.id}/tracks/{track.id}/notes",
        json={"start_ticks": 0, "duration_ticks": 480, "pitch": 60, "lyrics": "hey"},
    )
    assert response.status_code == 422
    assert stored_notes(data, project) == []

    valid = client.post(
        f"/api/projects/{project.id}/tracks/{track.id}/notes",
        json={"start_ticks": 0, "duration_ticks": 480, "pitch": 60, "lyric": "hey"},
    )
    assert valid.status_code == 200, valid.text
    assert valid.json()["lyric"] == "hey"


def test_rest_sequential_contiguous_notes_share_one_vocal_clip(tmp_path, monkeypatch):
    data = tmp_path / "data"
    project, track = create_project(data)
    monkeypatch.setattr(app_module, "store", ProjectStore(data / "projects"))
    client = TestClient(app_module.app)

    first = client.post(
        f"/api/projects/{project.id}/tracks/{track.id}/notes",
        json={"start_ticks": 0, "duration_ticks": 480, "pitch": 60, "lyric": "la"},
    )
    second = client.post(
        f"/api/projects/{project.id}/tracks/{track.id}/notes",
        json={"start_ticks": 480, "duration_ticks": 480, "pitch": 62, "lyric": "la"},
    )
    assert first.status_code == 200, first.text
    assert second.status_code == 200, second.text

    saved = ProjectStore(data / "projects").get(project.id).tracks[0]
    assert len(saved.vocal_clips) == 1
    assert {note.clip_id for note in saved.notes} == {saved.vocal_clips[0].id}
    assert (saved.vocal_clips[0].start_ticks, saved.vocal_clips[0].duration_ticks) == (0, 960)

    separated = client.post(
        f"/api/projects/{project.id}/tracks/{track.id}/notes",
        json={"start_ticks": 2400, "duration_ticks": 480, "pitch": 64, "lyric": "la"},
    )
    assert separated.status_code == 200, separated.text
    saved = ProjectStore(data / "projects").get(project.id).tracks[0]
    assert len(saved.vocal_clips) == 2
    separated_clip = next(clip for clip in saved.vocal_clips if clip.start_ticks == 2400)
    assert saved.notes[-1].clip_id == separated_clip.id

    contiguous_again = client.post(
        f"/api/projects/{project.id}/tracks/{track.id}/notes",
        json={"start_ticks": 2880, "duration_ticks": 480, "pitch": 65, "lyric": "la"},
    )
    assert contiguous_again.status_code == 200, contiguous_again.text
    saved = ProjectStore(data / "projects").get(project.id).tracks[0]
    assert len(saved.vocal_clips) == 2
    separated_clip = next(clip for clip in saved.vocal_clips if clip.start_ticks == 2400)
    assert saved.notes[-1].clip_id == separated_clip.id
    assert (separated_clip.start_ticks, separated_clip.duration_ticks) == (2400, 960)


def test_rest_lyric_edit_regenerates_derived_phonemes(tmp_path, monkeypatch):
    data = tmp_path / "data"
    project, track = create_project(data)
    track.language = "zh"
    ProjectStore(data / "projects").save(project)
    monkeypatch.setattr(app_module, "store", ProjectStore(data / "projects"))
    client = TestClient(app_module.app)

    created = client.post(
        f"/api/projects/{project.id}/tracks/{track.id}/notes",
        json={"start_ticks": 0, "duration_ticks": 480, "pitch": 60, "lyric": "微"},
    )
    assert created.status_code == 200, created.text
    note_id = created.json()["id"]
    saved = ProjectStore(data / "projects").get(project.id).tracks[0]
    assert [phoneme.symbol for phoneme in saved.notes[0].phonemes] == ["uei"]

    updated = client.patch(
        f"/api/projects/{project.id}/tracks/{track.id}/notes/{note_id}",
        json={"lyric": "清"},
    )
    assert updated.status_code == 200, updated.text
    assert [phoneme["symbol"] for phoneme in updated.json()["phonemes"]] == ["tɕʰ", "iŋ"]
    saved = ProjectStore(data / "projects").get(project.id).tracks[0]
    assert [phoneme.symbol for phoneme in saved.notes[0].phonemes] == ["tɕʰ", "iŋ"]
