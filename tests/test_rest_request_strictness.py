import inspect

from fastapi.testclient import TestClient

import bdf_studio.server.app as app_module
from bdf_studio.core.models import VideoClip
from bdf_studio.core.project_store import ProjectStore


def client_for(tmp_path, monkeypatch):
    data = tmp_path / "data"
    store = ProjectStore(data / "projects")
    project = store.create("Strict REST Requests")
    store.save(project)
    monkeypatch.setattr(app_module, "store", ProjectStore(data / "projects"))
    monkeypatch.setattr(app_module, "DATA", data)
    return TestClient(app_module.app), data, project


def test_track_creation_rejects_misspelled_type_key_without_mutation(tmp_path, monkeypatch):
    client, data, project = client_for(tmp_path, monkeypatch)
    before = len(ProjectStore(data / "projects").get(project.id).tracks)

    result = client.post(f"/api/projects/{project.id}/tracks", json={"name": "Keys", "track_type": "midi"})
    assert result.status_code == 422
    assert len(ProjectStore(data / "projects").get(project.id).tracks) == before

    valid = client.post(f"/api/projects/{project.id}/tracks", json={"name": "Keys", "type": "midi"})
    assert valid.status_code == 200, valid.text
    assert valid.json()["type"] == "midi"
    assert len(ProjectStore(data / "projects").get(project.id).tracks) == before + 1


def test_project_organization_rejects_misspelled_tag_key_without_mutation(tmp_path, monkeypatch):
    client, data, project = client_for(tmp_path, monkeypatch)

    result = client.patch(f"/api/projects/{project.id}/organization", json={"tag": ["vip"]})
    assert result.status_code == 422
    assert ProjectStore(data / "projects").get(project.id).metadata.get("tags") is None

    valid = client.patch(f"/api/projects/{project.id}/organization", json={"tags": ["vip"]})
    assert valid.status_code == 200, valid.text
    assert ProjectStore(data / "projects").get(project.id).metadata.get("tags") == ["vip"]


def test_video_patch_rejects_misspelled_fade_key_without_mutation(tmp_path, monkeypatch):
    client, data, project = client_for(tmp_path, monkeypatch)
    stored = ProjectStore(data / "projects").get(project.id)
    stored.video_track.clip = VideoClip(path="movie.mp4", start_ticks=0, duration_ticks=960)
    ProjectStore(data / "projects").save(stored)

    result = client.patch(f"/api/projects/{project.id}/video-track/clip", json={"fadeInMs": 500})
    assert result.status_code == 422
    assert ProjectStore(data / "projects").get(project.id).video_track.clip.fade_in_ms == 0

    valid = client.patch(f"/api/projects/{project.id}/video-track/clip", json={"fade_in_ms": 500})
    assert valid.status_code == 200, valid.text
    assert ProjectStore(data / "projects").get(project.id).video_track.clip.fade_in_ms == 500


def test_all_public_request_models_use_strict_extra_key_contract():
    request_models = []
    for name, cls in vars(app_module).items():
        if not name.endswith("Request") or name == "Request" or not inspect.isclass(cls):
            continue
        if issubclass(cls, app_module.StrictRequestModel):
            continue
        request_models.append(name)
    assert request_models == []
