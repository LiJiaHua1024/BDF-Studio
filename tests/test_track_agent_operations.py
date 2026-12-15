import json
from types import SimpleNamespace

import pytest

from bdf_studio.core import editing
from bdf_studio.core.project_store import ProjectStore


def test_update_duplicate_reorder_delete_track_semantics(tmp_path):
    store = ProjectStore(tmp_path / "projects")
    project = store.create("tracks")
    track = project.tracks[0]

    updated = editing.update_track(project, track.id, {"name": "Lead", "color": "#1122aa", "volume": 0.65, "pan": -0.25, "mute": True, "midi_channel": 2, "midi_program": 40, "midi_input_device_id": "input-a", "midi_input_device_name": "Controller A", "midi_input_channel": 3, "midi_input_mode": "polyphonic", "midi_monitor_enabled": False})
    assert updated.name == "Lead"
    assert updated.volume == 0.65
    assert updated.pan == -0.25
    assert updated.midi_channel == 2
    assert updated.midi_input_device_id == "input-a"
    assert updated.midi_input_device_name == "Controller A"
    assert updated.midi_input_channel == 3
    assert updated.midi_input_mode == "polyphonic"
    assert updated.midi_monitor_enabled is False

    boosted = editing.update_track(project, track.id, {"volume": 1.2, "name": "Boosted Lead"})
    assert boosted.volume == 1.2
    assert boosted.name == "Boosted Lead"
    for invalid_volume in (-0.01, 2.01):
        with pytest.raises(ValueError, match="volume"):
            editing.update_track(project, track.id, {"volume": invalid_volume, "name": "bad"})
        assert project.track(track.id).name == "Boosted Lead"
        assert project.track(track.id).volume == 1.2
    for invalid_volume in (-0.01, 2.01, float("nan"), float("inf")):
        with pytest.raises(ValueError, match="volume"):
            type(track).model_validate({**track.model_dump(mode="json"), "volume": invalid_volume})
    for invalid_pan in (-1.01, 1.01, float("nan"), float("inf")):
        with pytest.raises(ValueError, match="pan"):
            type(track).model_validate({**track.model_dump(mode="json"), "pan": invalid_pan})
    with pytest.raises(ValueError, match="midi_channel"):
        editing.update_track(project, track.id, {"midi_channel": 16})
    with pytest.raises(ValueError, match="midi_input_channel"):
        editing.update_track(project, track.id, {"midi_input_channel": 16})
    with pytest.raises(ValueError, match="midi_input_mode"):
        editing.update_track(project, track.id, {"midi_input_mode": "stereo"})
    cleared = editing.update_track(project, track.id, {"midi_input_device_id": "", "midi_input_channel": None})
    assert cleared.midi_input_device_id is None
    assert cleared.midi_input_channel is None

    voiced = editing.update_track(project, track.id, {"voice_id": "voice-a", "reference_voice_path": "/tmp/reference.wav"})
    assert voiced.voice_id == "voice-a"
    assert voiced.reference_voice_path == "/tmp/reference.wav"

    second = editing.duplicate_track(project, track.id, "Harmony")
    assert second.id != track.id
    assert project.tracks.index(second) == 1
    assert second.render_path is None and second.render_fingerprint is None
    reordered = editing.reorder_track(project, second.id, 0)
    assert project.tracks[0].id == reordered.id
    assert editing.delete_track(project, second.id) is True
    assert [item.id for item in project.tracks] == [track.id]


def test_cli_and_mcp_track_atoms_share_persistent_state(tmp_path, monkeypatch):
    import bdf_studio.cli as cli
    import bdf_studio.mcp_server as mcp

    store = ProjectStore(tmp_path / "projects")
    project = store.create("agent tracks")
    track = project.tracks[0]
    monkeypatch.setattr(cli, "services", lambda: (store, None))
    monkeypatch.setattr(mcp, "store", store)

    cli.cmd_update_track(SimpleNamespace(project=project.id, track=track.id, patch_json=json.dumps({"name": "CLI lead", "solo": True, "pan": 0.4, "volume": 1.5, "midi_input_mode": "polyphonic", "midi_monitor_enabled": False})))
    assert store.get(project.id).tracks[0].name == "CLI lead"
    assert store.get(project.id).tracks[0].volume == 1.5
    assert store.get(project.id).tracks[0].midi_input_mode == "polyphonic"
    assert store.get(project.id).tracks[0].midi_monitor_enabled is False

    duplicate_payload = json.loads(mcp.duplicate_track(project.id, track.id, "MCP harmony"))
    assert duplicate_payload["id"] != track.id
    assert store.get(project.id).tracks[1].name == "MCP harmony"

    order_payload = json.loads(mcp.reorder_track(project.id, duplicate_payload["id"], 0))
    assert order_payload["order"][0] == duplicate_payload["id"]

    cli.cmd_delete_track(SimpleNamespace(project=project.id, track=duplicate_payload["id"]))
    assert len(store.get(project.id).tracks) == 1
    mcp_updated = json.loads(mcp.update_track(project.id, track.id, {"midi_input_mode": "monophonic", "midi_monitor_enabled": True}))
    assert mcp_updated["midi_input_mode"] == "monophonic"
    assert mcp_updated["midi_monitor_enabled"] is True
    with pytest.raises(ValueError, match="unsupported track patch"):
        json.loads(mcp.update_track(project.id, track.id, {"type": "audio"}))
