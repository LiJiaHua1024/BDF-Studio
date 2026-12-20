import asyncio
import json
import subprocess
import time
from pathlib import Path

import pytest

from bdf_studio.core.models import Project, RenderJobStatus
from bdf_studio.core.project_store import ProjectStore
from bdf_studio.core.video import import_video_clip
from bdf_studio.core.video_composer import (
    analyze_video_motion,
    compose_video_music_caption,
    create_video_composer_session,
    prepare_video_music_scoring,
    video_composer_range,
)
from tests.test_video_track import make_fixture_video


def test_video_composer_analysis_prompt_range_and_sessions(tmp_path):
    source = make_fixture_video(tmp_path / "score.mp4", duration=2.0)
    project = Project(title="Composer")
    clip = import_video_clip(project, source, tmp_path / "media", 480)
    assert clip.start_ticks == 480

    analysis = analyze_video_motion(Path(clip.path), 0.0, 2.0)
    assert analysis["analysis_kind"] == "bdf_studio_measurable_video_signals"
    assert analysis["frames_analyzed"] >= 2
    assert 0.0 <= analysis["brightness"] <= 1.0
    assert analysis["motion"] >= 0.0

    caption = compose_video_music_caption("tense piano and strings", analysis)
    assert "tense piano and strings" in caption
    assert "not invented semantic scene understanding" in caption
    assert "1 fps" in caption

    prepared = prepare_video_music_scoring(project, "tense piano and strings")
    assert prepared["start_ticks"] == 480
    assert prepared["duration_seconds"] == pytest.approx(2.0, abs=0.08)
    assert prepared["range_label"] == "full video"

    project.metadata["playback_loop"] = {"start": 480, "end": 1440, "enabled": True}
    scoring_range = video_composer_range(project, use_loop=True)
    assert scoring_range["start_ticks"] == 480
    assert scoring_range["end_ticks"] == 1440
    assert scoring_range["range_label"] == "loop range"
    assert scoring_range["duration_seconds"] == pytest.approx(1.0)

    session = create_video_composer_session(project, "Main direction")
    assert session["title"] == "Main direction"
    assert project.metadata["video_composer_sessions"][0]["id"] == session["id"]

    with pytest.raises(ValueError, match="does not overlap"):
        project.metadata["playback_loop"] = {"start": 480 + clip.duration_ticks + 960, "end": 480 + clip.duration_ticks + 1440, "enabled": True}
        video_composer_range(project, use_loop=True)
    with pytest.raises(ValueError, match="describe the music"):
        compose_video_music_caption(" ", analysis)


def test_video_composer_rejects_too_long_instead_of_truncating(tmp_path):
    frames = tmp_path / "long.mp4"
    subprocess.run([
        "ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "color=black:size=32x32:rate=1:duration=181",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", str(frames),
    ], check=True, capture_output=True)
    project = Project(title="Long composer")
    import_video_clip(project, frames, tmp_path / "media", 0)
    with pytest.raises(ValueError, match="180-second"):
        prepare_video_music_scoring(project, "long underscore")


def test_video_composer_api_cli_and_mcp(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("BDF_STUDIO_CI_SYNTH_FIXTURE", "1")
    fixture = make_fixture_video(tmp_path / "fixture.mp4", duration=1.5)

    from fastapi.testclient import TestClient

    import bdf_studio.mcp_server as mcp_module
    import bdf_studio.server.app as app_module
    from bdf_studio.server.render_service import RenderService

    store_root = tmp_path / "stores"
    monkeypatch.setattr(app_module.store, "root", store_root)
    monkeypatch.setattr(mcp_module.store, "root", store_root)
    monkeypatch.setattr(mcp_module, "render_service", RenderService(mcp_module.store, tmp_path / "mcp-renders"))
    monkeypatch.setattr(app_module, "UPLOADS", tmp_path / "uploads")
    client = TestClient(app_module.app)
    created = client.post("/api/projects", json={"title": "Video composer API"}).json()
    project_id = created["id"]
    with fixture.open("rb") as handle:
        imported = client.post(f"/api/projects/{project_id}/video-track/import", data={"start_ticks": 0}, files={"file": ("api-video.mp4", handle, "video/mp4")})
    assert imported.status_code == 200, imported.text

    missing = client.post(f"/api/projects/{project_id}/video-composer/sessions/{'missing'}/generate-music", json={"prompt": "x"})
    assert missing.status_code == 404
    session_response = client.post(f"/api/projects/{project_id}/video-composer/sessions", json={"title": "API session"})
    assert session_response.status_code == 200, session_response.text
    session_id = session_response.json()["id"]
    stale_snapshot = client.get(f"/api/projects/{project_id}").json()
    generated = client.post(
        f"/api/projects/{project_id}/video-composer/sessions/{session_id}/generate-music",
        json={"prompt": "brooding electronic underscore", "use_loop": False},
    )
    assert generated.status_code == 200, generated.text
    payload = generated.json()
    assert payload["job"]["mode"] == "text2music"
    assert payload["job"]["arrangement_start_ticks"] == 0
    assert payload["job"]["duration_seconds"] == pytest.approx(1.5, abs=0.1)
    assert "brooding electronic underscore" in payload["caption"]
    assert payload["analysis"]["frames_analyzed"] >= 1
    messages = payload["session"]["messages"]
    assert [item["role"] for item in messages] == ["user", "assistant"]
    assert messages[1]["job_id"] == payload["job"]["id"]
    state = client.get(f"/api/projects/{project_id}/video-composer")
    assert state.status_code == 200 and state.json()["sessions"][0]["id"] == session_id

    # A stale full-project autosave may carry legitimate user edits, but it must not
    # erase server-owned chat/session state created after that snapshot was taken.
    stale_snapshot["updated_at"] = time.time() + 1.0
    stale_snapshot["title"] = "Video composer API edited"
    saved = client.put(f"/api/projects/{project_id}", json=stale_snapshot)
    assert saved.status_code == 200, saved.text
    assert saved.json()["title"] == "Video composer API edited"
    assert saved.json()["metadata"]["video_composer_sessions"][0]["id"] == session_id

    # CLI uses the same persisted session and completes synchronously in fixture mode.
    from bdf_studio import cli
    cli_project = Project(title="CLI composer")
    monkeypatch.setattr(cli, "DATA", tmp_path / "cli-data")
    cli_store = ProjectStore(cli.DATA / "projects")
    import_video_clip(cli_project, fixture, tmp_path / "cli-media", 0)
    cli_store.save(cli_project)
    cli.main(["video-compose", cli_project.id, "--prompt", "cli pulse"])
    cli_payload = json.loads(capsys.readouterr().out)
    assert cli_payload["job"]["status"] == RenderJobStatus.COMPLETED
    assert cli_payload["session"]["messages"][0]["text"] == "cli pulse"
    updated = cli_store.get(cli_project.id)
    assert updated.metadata["video_composer_sessions"]
    generated_track = next(track for track in updated.tracks if track.type.value == "accompaniment")
    assert generated_track.clips[-1].label == "Generated instrumental"

    # MCP can continue the same CLI session by id and also completes synchronously in fixture mode.
    mcp_project = Project(title="MCP composer")
    import_video_clip(mcp_project, fixture, tmp_path / "mcp-media", 0)
    mcp_module.store.save(mcp_project)
    first = json.loads(asyncio.run(mcp_module.video_compose_music(mcp_project.id, "first cue")))
    second = json.loads(asyncio.run(mcp_module.video_compose_music(mcp_project.id, "more urgency", session_id=first["session"]["id"])))
    assert first["job"]["status"] == RenderJobStatus.COMPLETED
    assert second["session"]["id"] == first["session"]["id"]
    assert [item["role"] for item in second["session"]["messages"]] == ["user", "assistant", "user", "assistant"]
    assert len(second["session"]["messages"][-1]["analysis"]["scene_change_times"]) >= 0
    assert "Session refinement context" in second["caption"] and "first cue" in second["caption"]


def test_video_compose_mcp_tool_is_registered():
    source = Path("bdf_studio/mcp_server.py").read_text(encoding="utf-8")
    cli_source = Path("bdf_studio/cli.py").read_text(encoding="utf-8")
    assert "mcp.tool()(video_compose_music)" in source
    assert '"video-compose"' in cli_source


def test_video_composer_frontend_scroll_and_overlap_hit_contract():
    monitor = Path("frontend/src/components/VideoMonitor.tsx").read_text(encoding="utf-8")
    arrangement = Path("frontend/src/components/ArrangementView.tsx").read_text(encoding="utf-8")
    assert "element.scrollTop = element.scrollHeight" in monitor
    assert "ref={messagesRef}" in monitor
    assert "return [...hitAudioClipList(track)].reverse().find" in arrangement
    assert "for (const clip of [...hitAudioClipList(track)].reverse())" in arrangement
