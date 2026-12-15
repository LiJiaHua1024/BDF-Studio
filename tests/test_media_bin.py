from pathlib import Path

import numpy as np
import soundfile as sf
from fastapi.testclient import TestClient

import bdf_studio.server.app as app_module
from bdf_studio.core.project_store import ProjectStore


def test_media_bin_lists_places_and_safely_deletes_audio(tmp_path, monkeypatch):
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    monkeypatch.setattr(app_module, "UPLOADS", uploads)
    store = ProjectStore(tmp_path / "projects")
    monkeypatch.setattr(app_module, "store", store)
    project = store.create("Media bin")
    source = tmp_path / "take one.wav"
    sf.write(source, np.zeros(24000, dtype=np.float32), 24000)
    client = TestClient(app_module.app)

    with source.open("rb") as handle:
        upload = client.post("/api/upload", files={"file": ("take one.wav", handle, "audio/wav")})
    assert upload.status_code == 200, upload.text
    media_name = Path(upload.json()["path"]).name

    listing = client.get("/api/media")
    assert listing.status_code == 200
    rows = {item["file_name"]: item for item in listing.json()}
    item = rows[media_name]
    assert item["name"] == "take one.wav"
    assert item["valid"] is True
    assert item["duration_seconds"] == 1.0
    assert item["sample_rate"] == 24000
    assert item["channels"] == 1

    placed = client.post(f"/api/projects/{project.id}/media/clip", json={"media_name": media_name, "start_ticks": 480})
    assert placed.status_code == 200, placed.text
    assert placed.json()["clip"]["duration_ticks"] == 960
    stored = store.get(project.id)
    assert stored.tracks[-1].type == "audio"
    assert stored.tracks[-1].clips[0].path == item["path"]

    blocked = client.delete(f"/api/media/{media_name}")
    assert blocked.status_code == 409
    client.delete(f"/api/projects/{project.id}")
    deleted = client.delete(f"/api/media/{media_name}")
    assert deleted.status_code == 200
    assert not (uploads / media_name).exists()
    assert media_name not in {row["file_name"] for row in client.get("/api/media").json()}


def test_media_bin_rejects_missing_media_invalid_audio_and_vocal_target(tmp_path, monkeypatch):
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    monkeypatch.setattr(app_module, "UPLOADS", uploads)
    store = ProjectStore(tmp_path / "projects")
    monkeypatch.setattr(app_module, "store", store)
    project = store.create("Media validation")
    client = TestClient(app_module.app)

    assert client.post(f"/api/projects/{project.id}/media/clip", json={"media_name": "missing.wav"}).status_code == 404
    bad = uploads / "upload_bad_bad.wav"
    bad.write_bytes(b"not audio")
    listing = client.get("/api/media").json()
    row = next(item for item in listing if item["file_name"] == bad.name)
    assert row["valid"] is False
    assert client.post(f"/api/projects/{project.id}/media/clip", json={"media_name": bad.name}).status_code == 422

    source = tmp_path / "valid.wav"
    sf.write(source, np.zeros(1200, dtype=np.float32), 24000)
    with source.open("rb") as handle:
        upload = client.post("/api/upload", files={"file": ("valid.wav", handle, "audio/wav")})
    media_name = Path(upload.json()["path"]).name
    vocal_target = client.post(
        f"/api/projects/{project.id}/media/clip",
        json={"media_name": media_name, "track_id": project.tracks[0].id},
    )
    assert vocal_target.status_code == 422


def test_media_organization_persists_validates_and_cleans_up(tmp_path, monkeypatch):
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    monkeypatch.setattr(app_module, "UPLOADS", uploads)
    monkeypatch.setattr(app_module, "store", ProjectStore(tmp_path / "projects"))
    source = tmp_path / "take.wav"
    sf.write(source, np.zeros(2400, dtype=np.float32), 24000)
    client = TestClient(app_module.app)
    with source.open("rb") as handle:
        upload = client.post("/api/upload", files={"file": ("take.wav", handle, "audio/wav")})
    media_name = Path(upload.json()["path"]).name

    updated = client.patch(f"/api/media/{media_name}/organization", json={"tags": ["lead", "lead", "hook"], "folders": ["demos", "2026"]})
    assert updated.status_code == 200, updated.text
    assert updated.json()["tags"] == ["lead", "hook"]
    assert updated.json()["folders"] == ["demos", "2026"]
    listing = client.get("/api/media").json()
    row = next(item for item in listing if item["file_name"] == media_name)
    assert row["tags"] == ["lead", "hook"]
    assert row["folders"] == ["demos", "2026"]

    renamed = client.patch(f"/api/media/{media_name}/organization", json={"display_name": "Lead take 03"})
    assert renamed.status_code == 200, renamed.text
    assert renamed.json()["name"] == "Lead take 03"
    assert renamed.json()["file_name"] == media_name
    assert client.patch(f"/api/media/{media_name}/organization", json={"display_name": "x" * 121}).status_code == 422

    partial = client.patch(f"/api/media/{media_name}/organization", json={"tags": ["alt"]})
    assert partial.status_code == 200
    assert partial.json()["tags"] == ["alt"]
    assert partial.json()["folders"] == ["demos", "2026"]
    assert client.patch(f"/api/media/{media_name}/organization", json={"tags": ["x" * 41]}).status_code == 422

    cleared = client.patch(f"/api/media/{media_name}/organization", json={"tags": [], "folders": [], "display_name": ""})
    assert cleared.status_code == 200
    assert cleared.json()["tags"] == [] and cleared.json()["folders"] == []
    assert cleared.json()["name"] == "take.wav"
    assert media_name not in app_module.load_media_metadata()

    assert client.delete(f"/api/media/{media_name}").status_code == 200
    assert media_name not in app_module.load_media_metadata()


def test_audio_clip_process_endpoint_bakes_normalize_and_publishes_media(tmp_path, monkeypatch):
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    monkeypatch.setattr(app_module, "UPLOADS", uploads)
    store = ProjectStore(tmp_path / "projects")
    monkeypatch.setattr(app_module, "store", store)
    project = store.create("Clip processing")
    source = tmp_path / "quiet.wav"
    sr = 24000
    t = np.arange(sr // 2) / sr
    sf.write(source, (0.1 * np.sin(2 * np.pi * 220 * t)).astype(np.float32), sr)
    track = project.add_track(__import__("bdf_studio.core.models", fromlist=["Track"]).Track(name="Audio", type="audio"))
    from bdf_studio.core.models import AudioClip
    clip = AudioClip(path=str(source), start_ticks=0, duration_ticks=480)
    track.clips.append(clip)
    store.save(project)
    client = TestClient(app_module.app)

    response = client.post(
        f"/api/projects/{project.id}/tracks/{track.id}/clips/{clip.id}/process",
        json={"operation": "normalize"},
    )
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["clip"]["path"] != str(source)
    assert payload["clip"]["processing_history"][-1]["operation"] == "normalize"
    assert payload["media"]["file_name"] in payload["clip"]["path"]
    stored = store.get(project.id)
    assert stored.tracks[-1].clips[0].path == payload["clip"]["path"]
    data, out_sr = sf.read(payload["clip"]["path"], always_2d=True)
    assert out_sr == sr
    assert float(np.max(np.abs(data))) > 0.65

    invalid = client.post(
        f"/api/projects/{project.id}/tracks/{track.id}/clips/{clip.id}/process",
        json={"operation": "pitch_shift", "pitch_semitones": 0},
    )
    assert invalid.status_code == 422


def test_vocal_clip_to_midi_endpoint_creates_aligned_vocal_track(tmp_path, monkeypatch):
    store = ProjectStore(tmp_path / "projects")
    monkeypatch.setattr(app_module, "store", store)
    project = store.create("Vocal midi endpoint")
    track = project.add_track(__import__("bdf_studio.core.models", fromlist=["Track"]).Track(name="Audio", type="audio"))
    from bdf_studio.core.models import AudioClip, Note, Track
    clip = AudioClip(path="/tmp/source.wav", start_ticks=960, duration_ticks=480)
    track.clips.append(clip)
    store.save(project)

    def fake_convert(project_arg, clip_arg):
        assert clip_arg.id == clip.id
        converted = project_arg.add_track(Track(name="Vocal MIDI — source", type="vocal", language="en"))
        converted.notes.append(Note(start_ticks=960, duration_ticks=240, pitch=69, lyric="ah"))
        project_arg.metadata["vocal_midi_conversions"] = [{"track_id": converted.id, "note_count": 1}]
        return converted, {"track_id": converted.id, "note_count": 1, "lyric_error": None}

    monkeypatch.setattr(app_module, "vocal_midi_track_from_clip", fake_convert)
    client = TestClient(app_module.app)
    response = client.post(f"/api/projects/{project.id}/tracks/{track.id}/clips/{clip.id}/vocal-to-midi")
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["track"]["type"] == "vocal"
    assert payload["track"]["notes"][0]["start_ticks"] == 960
    stored = store.get(project.id)
    assert any(item.id == payload["track"]["id"] for item in stored.tracks)
    assert stored.metadata["vocal_midi_conversions"][0]["note_count"] == 1


def test_user_smart_collections_crud_validation_and_rule_evaluation(tmp_path, monkeypatch):
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    monkeypatch.setattr(app_module, "UPLOADS", uploads)
    monkeypatch.setattr(app_module, "store", ProjectStore(tmp_path / "projects"))
    client = TestClient(app_module.app)
    source = tmp_path / "long lead.wav"
    sf.write(source, np.zeros(24000 * 2, dtype=np.float32), 24000)
    with source.open("rb") as handle:
        upload = client.post("/api/upload", files={"file": ("long lead.wav", handle, "audio/wav")})
    media_name = Path(upload.json()["path"]).name
    client.patch(f"/api/media/{media_name}/organization", json={"tags": ["lead"], "folders": ["demos"]})

    payload = {
        "name": "Long leads",
        "match": "all",
        "rules": [
            {"field": "duration_seconds", "operator": "gte", "value": "1.5"},
            {"field": "tag", "operator": "includes", "value": "lead"},
            {"field": "valid", "operator": "is", "value": "true"},
        ],
    }
    created = client.post("/api/media/smart-collections", json=payload)
    assert created.status_code == 200, created.text
    collection = created.json()
    assert collection["id"].startswith("smart_")
    assert client.get("/api/media/smart-collections").json()[0]["name"] == "Long leads"

    from bdf_studio.core.media_library import filter_media_smart_collection, list_media
    matches = filter_media_smart_collection(list_media(uploads), collection)
    assert [item["file_name"] for item in matches] == [media_name]

    payload["name"] = "Any leads"
    payload["match"] = "any"
    updated = client.patch(f"/api/media/smart-collections/{collection['id']}", json=payload)
    assert updated.status_code == 200
    assert updated.json()["match"] == "any"
    assert updated.json()["created_at"] == collection["created_at"]

    invalid = dict(payload, rules=[{"field": "duration_seconds", "operator": "contains", "value": "x"}])
    assert client.post("/api/media/smart-collections", json=invalid).status_code == 422
    deleted = client.delete(f"/api/media/smart-collections/{collection['id']}")
    assert deleted.status_code == 200
    assert client.get("/api/media/smart-collections").json() == []
    assert client.delete(f"/api/media/smart-collections/{collection['id']}").status_code == 404
