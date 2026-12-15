import json
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from bdf_studio.core.models import Project
from bdf_studio.core.video import (
    configure_video_track,
    detach_video_audio,
    import_video_clip,
    probe_video,
    reattach_video_audio,
    replace_video_clip,
    update_video_clip,
)


def make_fixture_video(path: Path, duration: float = 0.55, audio: bool = True) -> Path:
    command = [
        "ffmpeg", "-y", "-v", "error",
        "-f", "lavfi", "-i", f"testsrc2=size=160x90:rate=10:duration={duration}",
    ]
    if audio:
        command += ["-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=44100:duration={duration}"]
    command += ["-shortest", "-c:v", "libx264", "-pix_fmt", "yuv420p"]
    if audio:
        command += ["-c:a", "aac"]
    command += [str(path)]
    subprocess.run(command, check=True, capture_output=True)
    return path


def test_video_probe_import_configure_update_replace_and_detach(tmp_path):
    source = make_fixture_video(tmp_path / "score.mp4")
    project = Project(title="Video")
    metadata = probe_video(source)
    assert metadata["width"] == 160 and metadata["height"] == 90 and metadata["has_audio"] is True

    clip = import_video_clip(project, source, tmp_path / "media", start_ticks=240)
    assert project.video_track.clip is not None
    assert clip.start_ticks == 240
    assert clip.duration_ticks > 0
    assert Path(clip.path).parent == tmp_path / "media"
    assert project.duration_ticks() >= 240 + clip.duration_ticks
    with pytest.raises(ValueError, match="only one video segment"):
        import_video_clip(project, source, tmp_path / "media", 0)

    state = configure_video_track(project, visible=False, mute=True, solo=True, volume=0.35)
    assert state.visible is False and state.mute is True and state.solo is True and state.volume == 0.35
    with pytest.raises(ValueError, match="volume"):
        configure_video_track(project, volume=2.1)

    edited = update_video_clip(project, {"start_ticks": 480, "fade_in_ticks": 120, "fade_out_ticks": 120, "gain_db": -3, "label": "Cut A"})
    assert edited.start_ticks == 480 and edited.fade_in_ticks == 120 and edited.fade_out_ticks == 120 and edited.gain_db == -3 and edited.label == "Cut A"
    before = edited.model_copy(deep=True)
    with pytest.raises(ValueError, match="fades"):
        update_video_clip(project, {"fade_in_ticks": edited.duration_ticks})
    assert project.video_track.clip.model_dump() == before.model_dump()

    replacement_source = make_fixture_video(tmp_path / "replacement.mp4", duration=0.35)
    replaced = replace_video_clip(project, replacement_source, tmp_path / "media")
    assert replaced.start_ticks == 480
    assert replaced.duration_ticks == before.duration_ticks
    assert replaced.gain_db == -3
    assert replaced.label == "replacement"

    detached = detach_video_audio(project, tmp_path / "media")
    assert project.video_track.clip.audio_detached is True
    assert project.video_track.clip.detached_clip_id == detached.id
    audio_track = next(track for track in project.tracks if any(item.id == detached.id for item in track.clips))
    assert audio_track.type.value == "audio"
    assert detached.start_ticks == project.video_track.clip.start_ticks
    assert detached.duration_ticks == project.video_track.clip.duration_ticks
    with pytest.raises(ValueError, match="already detached"):
        detach_video_audio(project, tmp_path / "media")

    detached.gain_db = -6
    with pytest.raises(ValueError, match="would discard"):
        reattach_video_audio(project)
    assert project.video_track.clip.audio_detached is True
    detached.gain_db = project.video_track.clip.gain_db
    reattached = reattach_video_audio(project)
    assert reattached.audio_detached is False
    assert reattached.detached_clip_id is None
    assert not any(item.id == detached.id for track in project.tracks for item in track.clips)
    with pytest.raises(ValueError, match="not detached"):
        reattach_video_audio(project)


def test_video_track_api_cli_and_mcp(tmp_path, monkeypatch, capsys):
    media = tmp_path / "media"
    fixture = make_fixture_video(tmp_path / "api-video.mp4")
    monkeypatch.setenv("BDF_STUDIO_DATA_DIR", str(tmp_path / "data"))

    import bdf_studio.mcp_server as mcp_module
    import bdf_studio.server.app as app_module
    store_root = tmp_path / "stores"
    monkeypatch.setattr(app_module.store, "root", store_root)
    monkeypatch.setattr(mcp_module.store, "root", store_root)
    monkeypatch.setattr(app_module, "UPLOADS", media)
    client = TestClient(app_module.app)

    created = client.post("/api/projects", json={"title": "Video API"}).json()
    project_id = created["id"]
    configured = client.patch(f"/api/projects/{project_id}/video-track", json={"visible": False, "volume": 0.4, "mute": True})
    assert configured.status_code == 200, configured.text
    assert configured.json()["visible"] is False

    with fixture.open("rb") as handle:
        response = client.post(f"/api/projects/{project_id}/video-track/import", data={"start_ticks": 480}, files={"file": ("api-video.mp4", handle, "video/mp4")})
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["clip"]["start_ticks"] == 480
    assert payload["project"]["video_track"]["clip"]["has_audio"] is True

    patched = client.patch(f"/api/projects/{project_id}/video-track/clip", json={"fade_in_ticks": 120, "gain_db": -2.5})
    assert patched.status_code == 200, patched.text
    assert patched.json()["clip"]["fade_in_ticks"] == 120

    current_project = client.get(f"/api/projects/{project_id}").json()
    stale = json.loads(json.dumps(current_project))
    stale["updated_at"] = current_project["updated_at"] - 10
    stale["video_track"]["clip"] = None
    stale_response = client.put(f"/api/projects/{project_id}", json=stale)
    assert stale_response.status_code == 200
    assert stale_response.json()["video_track"]["clip"] is not None
    assert client.get(f"/api/projects/{project_id}").json()["video_track"]["clip"] is not None

    detached = client.post(f"/api/projects/{project_id}/video-track/detach-audio")
    assert detached.status_code == 200, detached.text
    assert detached.json()["project"]["video_track"]["clip"]["audio_detached"] is True
    reattached = client.post(f"/api/projects/{project_id}/video-track/reattach-audio")
    assert reattached.status_code == 200, reattached.text
    assert reattached.json()["project"]["video_track"]["clip"]["audio_detached"] is False

    from bdf_studio import cli
    cli_project = Project(title="CLI video")
    monkeypatch.setattr(cli, "DATA", tmp_path / "cli-data")
    from bdf_studio.core.project_store import ProjectStore
    ProjectStore(cli.DATA / "projects").save(cli_project)
    cli.main([
        "video-track", cli_project.id, "configure", "--visible", "true", "--volume", "0.7",
    ])
    configured_payload = json.loads(capsys.readouterr().out)
    assert configured_payload["volume"] == 0.7
    cli.main(["video-track", cli_project.id, "import", "--path", str(fixture), "--start-ticks", "240"])
    imported_payload = json.loads(capsys.readouterr().out)
    assert imported_payload["start_ticks"] == 240
    cli.main(["video-track", cli_project.id, "detach-audio"])
    assert json.loads(capsys.readouterr().out)["start_ticks"] == 240
    cli.main(["video-track", cli_project.id, "reattach-audio"])
    assert json.loads(capsys.readouterr().out)["audio_detached"] is False

    mcp_project = Project(title="MCP video")
    mcp_module.store.save(mcp_project)
    import_video_clip(mcp_project, fixture, media, 0)
    mcp_module.store.save(mcp_project)
    result = mcp_module.edit_video_track(mcp_project.id, "update", patch_json=json.dumps({"gain_db": -4}))
    assert json.loads(result)["gain_db"] == -4
    result = mcp_module.edit_video_track(mcp_project.id, "detach-audio")
    assert json.loads(result)["start_ticks"] == 0
    result = mcp_module.edit_video_track(mcp_project.id, "reattach-audio")
    assert json.loads(result)["audio_detached"] is False


def test_stale_project_snapshot_merges_atomic_video_replace_and_detach(tmp_path):
    from bdf_studio.server.app import merge_atomic_video_state

    source = make_fixture_video(tmp_path / "merge-source.mp4")
    replacement_source = make_fixture_video(tmp_path / "merge-replacement.mp4", duration=0.4)
    incoming = Project(title="Video merge")
    import_video_clip(incoming, source, tmp_path / "media", 240)
    incoming.video_track.clip.fade_in_ticks = 120
    incoming.video_track.clip.gain_db = -5
    current = incoming.model_copy(deep=True)

    replace_video_clip(current, replacement_source, tmp_path / "media")
    detach_video_audio(current, tmp_path / "media")
    incoming.title = "user edit survived"

    merged = merge_atomic_video_state(current, incoming)
    assert merged.title == "user edit survived"
    assert merged.video_track.clip.id == current.video_track.clip.id
    assert merged.video_track.clip.path == current.video_track.clip.path
    assert merged.video_track.clip.start_ticks == 240
    assert merged.video_track.clip.fade_in_ticks == 120
    assert merged.video_track.clip.gain_db == -5
    assert merged.video_track.clip.audio_detached is True
    detached_id = current.video_track.clip.detached_clip_id
    assert any(item.id == detached_id for track in merged.tracks for item in track.clips)
