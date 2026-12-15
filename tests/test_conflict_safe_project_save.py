import time

import numpy as np
import pytest
import soundfile as sf
from fastapi.testclient import TestClient

import bdf_studio.server.app as app_module
from bdf_studio.core.audio import read_audio
from bdf_studio.core.audio_editing import update_clip_warp_markers
from bdf_studio.core.models import (
    AudioClip,
    RenderJob,
    RenderJobStatus,
    RenderMode,
    TempoPoint,
    Track,
    TrackType,
    WarpMarker,
)
from bdf_studio.core.project_store import ProjectStore
from bdf_studio.server.render_service import RenderService


def make_client(tmp_path, monkeypatch):
    store = ProjectStore(tmp_path / "projects")
    service = RenderService(store, tmp_path / "renders")
    monkeypatch.setattr(app_module, "store", store)
    monkeypatch.setattr(app_module, "render_service", service)
    return TestClient(app_module.app), store, service


def put(client, project):
    response = client.put(f"/api/projects/{project.id}", json=project.model_dump(mode="json"))
    assert response.status_code == 200, response.text
    return response.json()


def test_stale_autosave_preserves_render_metadata_and_user_edit(tmp_path, monkeypatch):
    client, store, _ = make_client(tmp_path, monkeypatch)
    project = store.create("conflict safe")
    stale = project.model_copy(deep=True)
    stale.updated_at = time.time() - 10

    current = store.get(project.id)
    current.tracks[0].render_path = "/renders/p/job_x/vocal.wav"
    current.tracks[0].render_revision = 7
    current.tracks[0].render_fingerprint = "abc123"
    store.save(current)

    stale.title = "user edit"
    payload = put(client, stale)
    assert payload["title"] == "user edit"
    assert payload["tracks"][0]["render_path"] == "/renders/p/job_x/vocal.wav"
    assert payload["tracks"][0]["render_revision"] == 7
    assert payload["tracks"][0]["render_fingerprint"] == "abc123"


def test_stale_autosave_preserves_unacknowledged_job_created_track_but_aware_delete_wins(tmp_path, monkeypatch):
    client, store, service = make_client(tmp_path, monkeypatch)
    project = store.create("generated merge")
    stale = project.model_copy(deep=True)
    stale.updated_at = time.time() - 10

    current = store.get(project.id)
    generated = Track(name="SVC — source", type=TrackType.AUDIO, created_by_job_id="job_svc")
    generated.clips.append(AudioClip(path=f"/renders/{project.id}/job_svc/svc.wav", created_by_job_id="job_svc"))
    current.tracks.append(generated)
    store.save(current)
    service.jobs["job_svc"] = RenderJob(
        id="job_svc", project_id=project.id, mode=RenderMode.SVC,
        status=RenderJobStatus.COMPLETED, finished_at=time.time(), output_path=f"/renders/{project.id}/job_svc/svc.wav",
    )

    stale.title = "keep generated"
    payload = put(client, stale)
    assert payload["title"] == "keep generated"
    assert any(track["created_by_job_id"] == "job_svc" for track in payload["tracks"])

    aware = store.get(project.id)
    aware.tracks = [track for track in aware.tracks if track.created_by_job_id != "job_svc"]
    aware.touch()
    payload = put(client, aware)
    assert not any(track.get("created_by_job_id") == "job_svc" for track in payload["tracks"])


def test_stale_autosave_merges_repaint_output_without_losing_user_clip_edits(tmp_path, monkeypatch):
    client, store, service = make_client(tmp_path, monkeypatch)
    project = store.create("repaint merge")
    accompaniment = project.add_track(Track(name="BGM", type=TrackType.ACCOMPANIMENT))
    clip = AudioClip(path="/uploads/old.wav", start_ticks=240, duration_ticks=480, gain_db=-3.0)
    accompaniment.clips.append(clip)
    store.save(project)
    stale = store.get(project.id)
    stale.updated_at = time.time() - 10
    stale.tracks[-1].clips[0].start_ticks = 480

    current = store.get(project.id)
    current_clip = current.tracks[-1].clips[0]
    current_clip.path = f"/renders/{project.id}/job_repaint/accompaniment.wav"
    current_clip.duration_ticks = 960
    current_clip.label = "Repaint"
    current_clip.updated_by_job_id = "job_repaint"
    store.save(current)
    service.jobs["job_repaint"] = RenderJob(
        id="job_repaint", project_id=project.id, mode=RenderMode.REPAINT,
        status=RenderJobStatus.COMPLETED, finished_at=time.time(), output_path=current_clip.path,
    )

    payload = put(client, stale)
    merged = payload["tracks"][-1]["clips"][0]
    assert merged["path"].endswith("job_repaint/accompaniment.wav")
    assert merged["duration_ticks"] == 480
    assert merged["label"] == "Repaint"
    assert merged["start_ticks"] == 480
    assert merged["gain_db"] == -3.0
    assert merged["updated_by_job_id"] == "job_repaint"



def test_wrong_mode_repaint_conditioning_fields_return_422(tmp_path, monkeypatch):
    client, store, service = make_client(tmp_path, monkeypatch)
    project = store.create("wrong-mode repaint conditioning")

    cases = [
        ("/render/cover", {"caption": "target style", "repaint_strength": 0.5}, "repaint_strength applies only"),
        ("/render/svc", {"source_audio": "source.wav", "reference_voice": "reference.wav", "lyrics": "wrong mode"}, "lyrics apply only"),
        ("/render/svc", {"source_audio": "source.wav", "reference_voice": "reference.wav", "cover_strength": 0.5}, "cover_strength applies only"),
        ("/render/text2music", {"caption": "target style", "duration_seconds": 2.0, "cover_strength": 0.5}, "cover_strength applies only"),
    ]
    for route, payload, message in cases:
        before = len(service.jobs)
        response = client.post(f"/api/projects/{project.id}{route}", json=payload)
        assert response.status_code == 422, response.text
        assert message in response.json()["detail"]
        assert len(service.jobs) == before


def test_music_enhance_endpoint_validation_and_nonfinite_consistency(tmp_path, monkeypatch):
    monkeypatch.setenv("BDF_STUDIO_CI_SYNTH_FIXTURE", "1")
    client, store, service = make_client(tmp_path, monkeypatch)
    project = store.create("music enhancer api validation")
    source = tmp_path / "api-source.wav"
    sr = 48000
    t = np.arange(sr) / sr
    sf.write(str(source), (0.2 * np.sin(2 * np.pi * 220 * t)).astype(np.float32), sr)
    track = project.add_track(Track(name="Source", type=TrackType.ACCOMPANIMENT))
    track.clips.append(AudioClip(path=str(source), start_ticks=0, duration_ticks=960))
    store.save(project)

    invalid_payloads = [
        ({"start_s": 0.0, "caption": "style"}, "requires start_s and end_s"),
        ({"start_s": 0.2, "end_s": 0.1, "caption": "style"}, "end must be greater"),
        ({"start_s": 0.0, "end_s": 0.5, "caption": " "}, "non-empty target-style caption"),
        ({"start_s": 0.0, "end_s": 0.5, "caption": "style", "cover_strength": 1.2}, "consistency must be between"),
        ({"start_s": 0.0, "end_s": 0.5, "caption": "style", "lyrics": "x" * 4097}, "at most 4096"),
    ]
    for payload, message in invalid_payloads:
        before = len(service.jobs)
        response = client.post(f"/api/projects/{project.id}/render/music-enhance", json=payload)
        assert response.status_code == 422, response.text
        assert message in response.json()["detail"]
        assert len(service.jobs) == before

    before = len(service.jobs)
    response = client.post(
        f"/api/projects/{project.id}/render/music-enhance",
        json={"start_s": 0.0, "end_s": 0.5, "caption": "style", "repaint_strength": 0.5},
    )
    assert response.status_code == 422, response.text
    assert "repaint_strength applies only" in response.json()["detail"]
    assert len(service.jobs) == before
    assert not (tmp_path / "renders" / project.id / "music_enhance_inputs").exists()

    response = client.post(
        f"/api/projects/{project.id}/render/repaint",
        json={"source_audio": str(source), "start_s": 0.0, "end_s": 0.5, "caption": "style", "cover_strength": 0.5},
    )
    assert response.status_code == 422, response.text
    assert "cover_strength applies only" in response.json()["detail"]
    assert len(service.jobs) == before

    empty = store.create("music enhancer empty")
    response = client.post(f"/api/projects/{empty.id}/render/music-enhance", json={"start_s": 0.0, "end_s": 0.5, "caption": "style"})
    assert response.status_code == 422, response.text
    assert "no audible audio" in response.json()["detail"]

def test_vocal2bgm_input_validation_returns_actionable_422(tmp_path, monkeypatch):
    client, store, _ = make_client(tmp_path, monkeypatch)
    project = store.create("vocal2bgm validation")
    audio = project.add_track(Track(name="Audio", type=TrackType.AUDIO))
    audio.clips.extend([
        AudioClip(path="/tmp/shared.wav", start_ticks=0, duration_ticks=960),
        AudioClip(path="/tmp/shared.wav", start_ticks=960, duration_ticks=960),
    ])
    vocal = project.add_track(Track(name="Lead", type=TrackType.VOCAL, render_path="/tmp/lead.wav", render_fingerprint="stale"))
    store.save(project)

    response = client.post(f"/api/projects/{project.id}/render/vocal2bgm", json={"source_audio": "/tmp/shared.wav"})
    assert response.status_code == 422
    assert "clip_id" in response.json()["detail"]

    response = client.post(f"/api/projects/{project.id}/render/vocal2bgm", json={"track_id": vocal.id})
    assert response.status_code == 422
    assert "stale" in response.json()["detail"]

    response = client.post(f"/api/projects/{project.id}/render/vocal2bgm", json={"source_audio": "/tmp/shared.wav", "clip_id": audio.clips[0].id, "music_track_classes": ["drums", "kazoo"]})
    assert response.status_code == 422
    assert "unsupported ACE-Step accompaniment track" in response.json()["detail"]

    response = client.post(f"/api/projects/{project.id}/render/vocal2bgm", json={"source_audio": "/tmp/shared.wav", "clip_id": audio.clips[0].id, "music_track_classes": ["drums", "strings"]})
    assert response.status_code == 200


    response = client.post(f"/api/projects/{project.id}/render/svc", json={"source_audio": "/tmp/shared.wav", "reference_voice": "/tmp/ref.wav"})
    assert response.status_code == 422
    assert "clip_id" in response.json()["detail"]


    response = client.post(f"/api/projects/{project.id}/render/separate", json={"source_audio": "/tmp/shared.wav"})
    assert response.status_code == 422
    assert "clip_id" in response.json()["detail"]

def test_instrument_layer_validation_returns_actionable_422(tmp_path, monkeypatch):
    client, store, _ = make_client(tmp_path, monkeypatch)
    project = store.create("instrument layer validation")
    response = client.post(f"/api/projects/{project.id}/render/instrument-layer", json={"source_audio": "/tmp/source.wav", "music_track": "kazoo"})
    assert response.status_code == 422
    assert "unsupported ACE-Step instrument layer" in response.json()["detail"]
    response = client.post(f"/api/projects/{project.id}/render/instrument-layer", json={"source_audio": "/tmp/source.wav", "music_track": "backing_vocals"})
    assert response.status_code == 422
    assert "vocal layer generation requires lyrics" in response.json()["detail"]


def test_text2music_validation_returns_actionable_422(tmp_path, monkeypatch):
    client, store, _ = make_client(tmp_path, monkeypatch)
    project = store.create("text2music validation")
    store.save(project)

    response = client.post(f"/api/projects/{project.id}/render/text2music", json={"caption": " ", "duration_seconds": 4, "arrangement_start_ticks": 960})
    assert response.status_code == 422
    assert "caption" in response.json()["detail"]

    response = client.post(f"/api/projects/{project.id}/render/text2music", json={"caption": "techno", "duration_seconds": 0.5, "arrangement_start_ticks": 960})
    assert response.status_code == 422
    assert "duration" in response.json()["detail"]

def test_whole_project_tempo_save_retargets_active_warp(tmp_path, monkeypatch):
    client, store, _ = make_client(tmp_path, monkeypatch)
    uploads = tmp_path / "uploads"
    monkeypatch.setattr(app_module, "UPLOADS", uploads)
    sr = 24000
    source = tmp_path / "source.wav"
    t = np.arange(sr * 4) / sr
    sf.write(str(source), (0.2 * np.sin(2 * np.pi * 220 * t)).astype(np.float32), sr, subtype="PCM_24")
    project = store.create("tempo warp hook")
    track = project.tracks[0]
    track.type = TrackType.AUDIO
    clip = AudioClip(path=str(source), start_ticks=0, duration_ticks=3840)
    track.clips.append(clip)
    update_clip_warp_markers(project, clip, [
        WarpMarker(source_seconds=0.0, target_seconds=0.0),
        WarpMarker(source_seconds=4.0, target_seconds=4.0),
    ], uploads)
    store.save(project)

    payload = store.get(project.id).model_copy(deep=True)
    payload.bpm = 60.0
    response = client.put(f"/api/projects/{project.id}", json=payload.model_dump(mode="json"))
    assert response.status_code == 200, response.text
    body = response.json()
    saved_clip = body["tracks"][0]["clips"][0]
    assert saved_clip["warp_markers"][-1]["target_ticks"] == pytest.approx(3840, abs=2)
    assert saved_clip["warp_markers"][-1]["target_seconds"] == pytest.approx(8.0, abs=0.002)
    assert saved_clip["duration_ticks"] == pytest.approx(3840, abs=2)
    assert len(read_audio(saved_clip["path"])[0]) == sr * 8

def test_whole_project_clip_move_across_tempo_map_retargets_active_warp(tmp_path, monkeypatch):
    client, store, _ = make_client(tmp_path, monkeypatch)
    uploads = tmp_path / "uploads"
    monkeypatch.setattr(app_module, "UPLOADS", uploads)
    sr = 24000
    source = tmp_path / "source.wav"
    t = np.arange(sr * 3) / sr
    sf.write(str(source), (0.2 * np.sin(2 * np.pi * 220 * t)).astype(np.float32), sr, subtype="PCM_24")
    project = store.create("tempo map warp move")
    project.tempo_map = [TempoPoint(ticks=960, bpm=60.0)]
    track = project.tracks[0]
    track.type = TrackType.AUDIO
    clip = AudioClip(path=str(source), start_ticks=0, duration_ticks=1920)
    track.clips.append(clip)
    update_clip_warp_markers(project, clip, [
        WarpMarker(source_seconds=0.0, target_seconds=0.0),
        WarpMarker(source_seconds=3.0, target_seconds=3.0),
    ], uploads)
    first_path = clip.path
    store.save(project)

    payload = store.get(project.id).model_copy(deep=True)
    payload.tracks[0].clips[0].start_ticks = 960
    response = client.put(f"/api/projects/{project.id}", json=payload.model_dump(mode="json"))
    assert response.status_code == 200, response.text
    saved_clip = response.json()["tracks"][0]["clips"][0]
    assert saved_clip["path"] != first_path
    assert saved_clip["warp_markers"][-1]["target_ticks"] == pytest.approx(1920, abs=2)
    assert saved_clip["warp_markers"][-1]["target_seconds"] == pytest.approx(4.0, abs=0.002)
    assert len(read_audio(saved_clip["path"])[0]) == sr * 4
