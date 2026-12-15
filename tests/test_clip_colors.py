import json
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import bdf_studio.cli as cli
import bdf_studio.mcp_server as mcp
import bdf_studio.server.app as app_module
from bdf_studio.core.editing import set_clip_color
from bdf_studio.core.midi_clips import create_midi_clip, create_midi_track, update_midi_clip
from bdf_studio.core.models import AudioClip, Track, TrackType
from bdf_studio.core.project_store import ProjectStore


def test_clip_color_overrides_core_api_cli_mcp(tmp_path, monkeypatch):
    store = ProjectStore(tmp_path / "projects")
    project = store.create("clip colors")
    audio_track = project.add_track(Track(name="Audio", type=TrackType.AUDIO, color="#ff8f5a", voice_id="", language=""))
    audio = AudioClip(path="missing.wav", start_ticks=0, duration_ticks=960, label="Take")
    audio_track.clips.append(audio)
    midi_track = create_midi_track(project, "Keys")
    midi = create_midi_clip(project, midi_track.id, 0, 960, "Riff")
    store.save(project)

    kind, updated = set_clip_color(project, audio.id, "#E45C7A")
    assert kind == "audio" and updated.color == "#e45c7a"
    kind, updated = set_clip_color(project, midi.id, "#46a3ff")
    assert kind == "midi" and updated.color == "#46a3ff"
    with pytest.raises(ValueError, match="#RRGGBB"):
        set_clip_color(project, midi.id, "red")
    assert midi.color == "#46a3ff"
    kind, updated = set_clip_color(project, midi.id, "")
    assert updated.color is None
    update_midi_clip(project, midi.id, {"color": "#9b7e46"})
    assert midi.color == "#9b7e46"
    with pytest.raises(ValueError, match="#RRGGBB"):
        update_midi_clip(project, midi.id, {"color": "blue"})
    assert midi.color == "#9b7e46"
    with pytest.raises(ValueError, match="#RRGGBB"):
        AudioClip.model_validate({"path": "missing.wav", "color": "red"})
    store.save(project)

    monkeypatch.setattr(app_module, "store", store)
    monkeypatch.setattr(cli, "services", lambda: (store, None))
    monkeypatch.setattr(mcp, "store", store)
    client = TestClient(app_module.app)
    response = client.post(f"/api/projects/{project.id}/clips/{audio.id}/color", json={"color": "#2fb996"})
    assert response.status_code == 200, response.text
    assert response.json()["kind"] == "audio"
    assert response.json()["clip"]["color"] == "#2fb996"
    response = client.post(f"/api/projects/{project.id}/clips/{midi.id}/color", json={"color": None})
    assert response.status_code == 200, response.text
    assert response.json()["clip"]["color"] is None

    cli.cmd_set_clip_color(SimpleNamespace(project=project.id, clip=midi.id, color="#e6a23c"))
    assert store.get(project.id).tracks[-1].midi_clips[0].color == "#e6a23c"
    payload = json.loads(mcp.set_clip_color_tool(project.id, audio.id, ""))
    assert payload["kind"] == "audio" and payload["clip"]["color"] is None
    saved_audio = next(item for item in store.get(project.id).tracks if item.id == audio_track.id)
    assert saved_audio.clips[0].color is None
