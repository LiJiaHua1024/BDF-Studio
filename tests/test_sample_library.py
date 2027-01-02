import json
from pathlib import Path

import pytest

from bdf_studio.core.models import (
    Breath,
    EnvelopePoint,
    MidiClip,
    MidiControlPoint,
    MidiNote,
    Note,
    Project,
    Track,
    TrackType,
    VocalClip,
)
from bdf_studio.core.project_store import ProjectStore
from bdf_studio.core.sample_library import LocalSampleLibrary


def make_project():
    project = Project(title="Sample Source")
    midi_track = Track(name="MIDI", type=TrackType.MIDI)
    midi_clip = MidiClip(
        name="Lead riff",
        start_ticks=480,
        duration_ticks=960,
        notes=[MidiNote(start_ticks=0, duration_ticks=240, pitch=60, velocity=100), MidiNote(start_ticks=240, duration_ticks=240, pitch=64, velocity=96)],
        controller_curves={"cc1": [MidiControlPoint(tick=0, value=20), MidiControlPoint(tick=240, value=90)]},
    )
    midi_track.midi_clips.append(midi_clip)
    vocal_track = Track(name="Vocal", type=TrackType.VOCAL)
    vocal_clip = VocalClip(name="Hook", start_ticks=960, duration_ticks=960)
    vocal_clip.automation.dynamic.append(EnvelopePoint(ticks=960, value=0.7))
    vocal_track.vocal_clips.append(vocal_clip)
    vocal_track.notes.extend([
        Note(start_ticks=960, duration_ticks=480, pitch=60, lyric="你", clip_id=vocal_clip.id),
        Note(start_ticks=1440, duration_ticks=480, pitch=62, lyric="好", clip_id=vocal_clip.id),
    ])
    vocal_track.breaths.append(Breath(start_ticks=1200, duration_ticks=120, intensity=1.3))
    project.tracks.extend([midi_track, vocal_track])
    return project, midi_track, midi_clip, vocal_track, vocal_clip


def test_midi_sample_save_list_insert_delete(tmp_path):
    project, midi_track, midi_clip, _, _ = make_project()
    library = LocalSampleLibrary(tmp_path / "samples")
    metadata = library.save_midi_sample(project, midi_clip.id, "  Riff   Sample ", "local riff", ["midi", "midi", "hook"])
    assert metadata["name"] == "Riff Sample"
    assert metadata["kind"] == "midi"
    assert metadata["note_count"] == 2
    assert metadata["local_only"] is True
    listed = library.list_samples("hook")[0]
    assert listed["id"] == metadata["id"]
    assert "payload" not in listed
    assert library.list_samples("absent") == []

    target = Project(title="Target")
    target_track = Track(name="Target MIDI", type=TrackType.MIDI)
    target.tracks.append(target_track)
    result = library.insert_sample(target, metadata["id"], target_track.id, 1920)
    inserted = result["clip"]
    assert result["kind"] == "midi"
    assert inserted.id != midi_clip.id
    assert inserted.start_ticks == 1920
    assert inserted.duration_ticks == 960
    assert [(note.start_ticks, note.pitch) for note in inserted.notes] == [(0, 60), (240, 64)]
    assert [point.value for point in inserted.controller_curves["cc1"]] == [20, 90]
    assert all(note.id not in {item.id for item in midi_clip.notes} for note in inserted.notes)
    assert library.delete_sample(metadata["id"])
    assert not library.delete_sample(metadata["id"])


def test_vocal_sample_preserves_notes_automation_breaths_and_rejects_overlap(tmp_path):
    project, _, _, vocal_track, vocal_clip = make_project()
    library = LocalSampleLibrary(tmp_path / "samples")
    metadata = library.save_vocal_sample(project, vocal_track.id, vocal_clip.id, "Hook Sample", tags=["vocal"])
    assert metadata["kind"] == "vocal"
    assert metadata["note_count"] == 2
    assert metadata["breath_count"] == 1

    target = Project(title="Target")
    target_track = Track(name="Target Vocal", type=TrackType.VOCAL)
    target.tracks.append(target_track)
    result = library.insert_sample(target, metadata["id"], target_track.id, 2400)
    assert result["kind"] == "vocal"
    assert result["vocal_notes_pasted"] == 2
    assert result["breaths_pasted"] == 1
    pasted_clip = next(item for item in target_track.vocal_clips if item.id == result["clip_id"])
    assert pasted_clip.id != vocal_clip.id
    assert (pasted_clip.start_ticks, pasted_clip.duration_ticks) == (2400, 960)
    assert [(point.ticks, point.value) for point in pasted_clip.automation.dynamic] == [(2400, 0.7)]
    pasted_notes = [note for note in target_track.notes if note.clip_id == pasted_clip.id]
    assert [(note.start_ticks, note.lyric, note.clip_id) for note in pasted_notes] == [(2400, "你", pasted_clip.id), (2880, "好", pasted_clip.id)]
    assert any(breath.start_ticks == 2640 and breath.intensity == 1.3 for breath in target_track.breaths)
    with pytest.raises(ValueError, match="overlaps"):
        library.insert_sample(target, metadata["id"], target_track.id, 2500)


def test_sample_validation_and_malformed_delete(tmp_path):
    project, midi_track, midi_clip, vocal_track, vocal_clip = make_project()
    library = LocalSampleLibrary(tmp_path / "samples")
    with pytest.raises(ValueError, match="name"):
        library.save_midi_sample(project, midi_clip.id, " ")
    with pytest.raises(ValueError, match="description"):
        library.save_midi_sample(project, midi_clip.id, "x", "x" * 501)
    with pytest.raises(KeyError):
        library.save_midi_sample(project, "missing", "x")
    metadata = library.save_midi_sample(project, midi_clip.id, "Malformed")
    path = tmp_path / "samples" / metadata["id"] / "sample.json"
    path.write_text("not json", encoding="utf-8")
    with pytest.raises(ValueError, match="unreadable"):
        library.insert_sample(project, metadata["id"], midi_track.id, 0)
    assert library.delete_sample(metadata["id"]), "corrupt samples must remain deletable"


def test_sample_api_cli_and_mcp(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    import bdf_studio.server.app as app_module

    project, midi_track, midi_clip, vocal_track, vocal_clip = make_project()
    store = ProjectStore(tmp_path / "api-projects")
    store.save(project)
    library = LocalSampleLibrary(tmp_path / "api-samples")
    monkeypatch.setattr(app_module, "store", store)
    monkeypatch.setattr(app_module, "sample_library", library)
    client = TestClient(app_module.app)

    response = client.post(f"/api/projects/{project.id}/samples/midi", json={"clip_id": midi_clip.id, "name": "API MIDI", "unknown": True})
    assert response.status_code == 422
    response = client.post(f"/api/projects/{project.id}/samples/midi", json={"clip_id": midi_clip.id, "name": "API MIDI", "description": "local", "tags": ["api"]})
    assert response.status_code == 200, response.text
    midi_meta = response.json()
    response = client.post(f"/api/projects/{project.id}/samples/vocal", json={"track_id": vocal_track.id, "clip_id": vocal_clip.id, "name": "API Vocal", "tags": ["api"]})
    assert response.status_code == 200, response.text
    vocal_meta = response.json()
    listed = client.get("/api/samples", params={"query": "api"}).json()
    assert {item["id"] for item in listed} == {midi_meta["id"], vocal_meta["id"]}
    assert all("payload" not in item and "source_clip_id" in item for item in listed)

    target_project = Project(title="API Target")
    target_project.tracks.append(Track(name="Target MIDI", type=TrackType.MIDI))
    target_project.tracks.append(Track(name="Target Vocal", type=TrackType.VOCAL))
    store.save(target_project)
    midi_target = target_project.tracks[0]
    vocal_target = target_project.tracks[1]
    response = client.post(f"/api/projects/{target_project.id}/samples/{midi_meta['id']}/insert", json={"target_track_id": midi_target.id, "start_ticks": 960, "extra": 1})
    assert response.status_code == 422
    response = client.post(f"/api/projects/{target_project.id}/samples/{midi_meta['id']}/insert", json={"target_track_id": midi_target.id, "start_ticks": 960})
    assert response.status_code == 200, response.text
    assert response.json()["clip"]["start_ticks"] == 960
    response = client.post(f"/api/projects/{target_project.id}/samples/{vocal_meta['id']}/insert", json={"target_track_id": vocal_target.id, "start_ticks": 1920})
    assert response.status_code == 200, response.text
    assert response.json()["vocal_notes_pasted"] == 2
    saved = store.get(target_project.id)
    assert saved.tracks[0].midi_clips[0].start_ticks == 960
    assert saved.tracks[1].vocal_clips[0].start_ticks == 1920

    # CLI uses isolated BDF_STUDIO_DATA_DIR and the same core library semantics.
    import os
    import subprocess
    import sys
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(tmp_path / "cli-data")
    cli_store = ProjectStore(tmp_path / "cli-data" / "projects")
    cli_store.save(project)
    cli_store.save(target_project)
    cli_library = LocalSampleLibrary(tmp_path / "cli-data" / "samples")
    cli_meta = cli_library.save_midi_sample(project, midi_clip.id, "CLI MIDI", tags=["cli"])
    listed = subprocess.run([sys.executable, "-m", "bdf_studio.cli", "list-samples", "--query", "cli"], cwd=Path(__file__).resolve().parent.parent, env=env, encoding="utf-8", capture_output=True)
    assert listed.returncode == 0, listed.stderr
    assert json.loads(listed.stdout)[0]["id"] == cli_meta["id"]
    inserted = subprocess.run([sys.executable, "-m", "bdf_studio.cli", "insert-sample", target_project.id, cli_meta["id"], midi_target.id, "--start-ticks", "480"], cwd=Path(__file__).resolve().parent.parent, env=env, encoding="utf-8", capture_output=True)
    assert inserted.returncode == 0, inserted.stderr
    assert json.loads(inserted.stdout)["clip"]["start_ticks"] == 480
    deleted = subprocess.run([sys.executable, "-m", "bdf_studio.cli", "delete-sample", cli_meta["id"]], cwd=Path(__file__).resolve().parent.parent, env=env, encoding="utf-8", capture_output=True)
    assert deleted.returncode == 0, deleted.stderr
    assert json.loads(deleted.stdout)["ok"] is True


@pytest.mark.asyncio
async def test_sample_mcp_tool(tmp_path):
    pytest.importorskip("mcp")
    import os
    import sys

    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(tmp_path / "mcp-data")
    params = StdioServerParameters(command=sys.executable, args=["-m", "bdf_studio.mcp_server", "--transport", "stdio", "--legacy-tools"], env=env)
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = await session.list_tools()
            assert {"save_midi_sample", "save_vocal_sample", "list_sample_clips", "insert_sample_clip", "delete_sample_clip"}.issubset({tool.name for tool in tools.tools})
            created = await session.call_tool("create_project", {"title": "MCP Sample Source"})
            project = json.loads(created.content[0].text)
            # Empty projects have no clips; tool presence/error behavior is still truthful.
            response = await session.call_tool("save_midi_sample", {"project_id": project["id"], "clip_id": "missing", "name": "bad"})
            assert response.isError
