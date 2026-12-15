import json
from types import SimpleNamespace

import numpy as np
import pytest

from bdf_studio.core import editing
from bdf_studio.core.audio import write_wav
from bdf_studio.core.effects import apply_room_effect
from bdf_studio.core.models import AudioClip
from bdf_studio.core.project_store import ProjectStore


def test_room_effect_spatial_dsp_is_real_and_scoped():
    sr = 48000
    data = np.zeros((sr // 5, 1), dtype=np.float32)
    data[0, 0] = 0.5

    transparent = apply_room_effect(data, sr, "studio_8", 0.0, 0.0, "vocal")
    np.testing.assert_allclose(transparent, data, atol=1e-7)
    non_vocal = apply_room_effect(data, sr, "church_30", -1.0, 1.0, "audio")
    np.testing.assert_allclose(non_vocal, data, atol=1e-7)

    positioned = apply_room_effect(data, sr, "church_30", -1.0, 1.0, "vocal")
    assert positioned.shape[1] == 2
    assert not np.allclose(positioned[:, 0], positioned[:, 1])
    left_energy = float(np.sum(positioned[:, 0] ** 2))
    right_energy = float(np.sum(positioned[:, 1] ** 2))
    assert left_energy > right_energy * 2.0
    # Convolution produces real nonzero energy after the dry impulse instead of a static label.
    assert np.max(np.abs(positioned[4300:7000])) > 1e-5

    studio = apply_room_effect(data, sr, "studio_8", 0.0, 1.0, "vocal")
    church = apply_room_effect(data, sr, "church_30", 0.0, 1.0, "vocal")
    assert not np.allclose(studio, church)


def test_room_validation_http_cli_and_mcp_roundtrip(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    import bdf_studio.cli as cli
    import bdf_studio.mcp_server as mcp
    from bdf_studio.server import app as server_app

    store = ProjectStore(tmp_path / "projects")
    project = store.create("room")
    track = project.tracks[0]
    monkeypatch.setattr(cli, "services", lambda: (store, None))
    monkeypatch.setattr(mcp, "store", store)
    monkeypatch.setattr(server_app, "store", store)

    updated = editing.update_track(project, track.id, {"room_x": -0.4, "room_distance": 0.65})
    assert updated.room_x == -0.4
    assert updated.room_distance == 0.65
    with pytest.raises(ValueError, match="room_distance"):
        editing.update_track(project, track.id, {"room_distance": 1.1})

    cli.cmd_set_room_size(SimpleNamespace(project=project.id, room_size="choir_16"))
    assert store.get(project.id).room_size == "choir_16"
    payload = json.loads(mcp.set_room_size(project.id, "church_30"))
    assert payload["room_size"] == "church_30"
    assert store.get(project.id).room_size == "church_30"
    with pytest.raises(ValueError, match="room_size"):
        mcp.set_room_size(project.id, "stadium")

    client = TestClient(server_app.app)
    response = client.post(f"/api/projects/{project.id}/room-size", json={"room_size": "studio_8"})
    assert response.status_code == 200
    assert response.json()["room_size"] == "studio_8"
    assert client.post(f"/api/projects/{project.id}/room-size", json={"room_size": "bad"}).status_code == 422
    response = client.patch(f"/api/projects/{project.id}/tracks/{track.id}", json={"room_x": 0.35, "room_distance": 0.5})
    assert response.status_code == 200
    assert response.json()["room_x"] == 0.35
    assert client.patch(f"/api/projects/{project.id}/tracks/{track.id}", json={"room_x": 2}).status_code == 422


def test_room_effect_is_integrated_in_export_track_buffers(tmp_path):
    from bdf_studio.exporters.master import _track_audio_buffers

    store = ProjectStore(tmp_path / "projects")
    project = store.create("room export")
    track = project.tracks[0]
    source = tmp_path / "voice.wav"
    data = np.zeros((4800, 1), dtype=np.float32)
    data[0, 0] = 0.5
    write_wav(source, data, 48000, normalize=False)
    track.clips.append(AudioClip(path=str(source), start_ticks=0, duration_ticks=480))
    project.room_size = "church_30"
    track.room_x = -0.8
    track.room_distance = 0.8

    positioned = _track_audio_buffers(project, track, 48000, apply_track_mixdown=False)[0][0]
    assert positioned.shape[1] == 2
    assert float(np.sum(positioned[:, 0] ** 2)) > float(np.sum(positioned[:, 1] ** 2))
    track.room_x = 0.0
    track.room_distance = 0.0
    transparent = _track_audio_buffers(project, track, 48000, apply_track_mixdown=False)[0][0]
    assert len(positioned) > len(transparent)
    assert float(np.max(np.abs(positioned[len(transparent):]))) > 1e-5
    assert not np.allclose(positioned[:len(transparent)], transparent)
