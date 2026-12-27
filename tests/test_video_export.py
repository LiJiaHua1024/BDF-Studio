import json
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from bdf_studio.core.audio import read_audio
from bdf_studio.core.models import Project
from bdf_studio.core.video import import_video_clip
from bdf_studio.exporters.master import embedded_video_audio_audible, export_master_wav
from bdf_studio.exporters.video import (
    VideoExportSettings,
    export_project_video,
    validate_video_export_settings,
    video_export_range_ticks,
)
from tests.test_video_track import make_fixture_video


def ffprobe_json(path: Path) -> dict:
    result = subprocess.run([
        "ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path),
    ], check=True, capture_output=True, encoding="utf-8")
    return json.loads(result.stdout)


def frame_mean(path: Path, at_seconds: float, width: int = 160, height: int = 90) -> float:
    result = subprocess.run([
        "ffmpeg", "-v", "error", "-ss", str(at_seconds), "-i", str(path),
        "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "gray", "-",
    ], check=True, capture_output=True)
    data = result.stdout
    assert len(data) >= width * height
    return sum(data[:width * height]) / (width * height)


def test_embedded_video_audio_participates_in_master_mix_and_mixer_state(tmp_path):
    source = make_fixture_video(tmp_path / "embedded.mp4", duration=0.6)
    project = Project(title="Embedded mix")
    import_video_clip(project, source, tmp_path / "media", 0)
    assert embedded_video_audio_audible(project) is True
    output = tmp_path / "master.wav"
    export_master_wav(project, output, sample_rate=12000)
    mixed, sr = read_audio(output)
    assert sr == 12000
    assert len(mixed) > 5000
    assert float((mixed ** 2).mean()) > 1e-5

    project.video_track.mute = True
    assert embedded_video_audio_audible(project) is False
    muted = tmp_path / "muted.wav"
    export_master_wav(project, muted, sample_rate=12000)
    data, _ = read_audio(muted)
    assert len(data) == 0 or float(abs(data).max()) < 1e-7
    project.video_track.mute = False
    project.video_track.solo = True
    assert embedded_video_audio_audible(project) is True
    project.video_track.clip.audio_detached = True
    assert embedded_video_audio_audible(project) is False


def test_export_project_video_range_codecs_and_black_padding(tmp_path):
    source = make_fixture_video(tmp_path / "score.mp4", duration=1.0)
    project = Project(title="Video export")
    clip = import_video_clip(project, source, tmp_path / "media", 480)  # 0.5s at 120 BPM
    assert clip.start_ticks == 480

    output = tmp_path / "whole.mp4"
    export_project_video(project, output, range_mode="whole", settings=VideoExportSettings(width=160, height=90, frame_rate=10, video_bitrate="1M", use_source_codecs=True))
    info = ffprobe_json(output)
    video = next(item for item in info["streams"] if item["codec_type"] == "video")
    audio = next(item for item in info["streams"] if item["codec_type"] == "audio")
    assert video["codec_name"] == "h264"
    assert audio["codec_name"] == "aac"
    assert video["width"] == 160 and video["height"] == 90
    assert abs(float(info["format"]["duration"]) - 1.5) < 0.12
    assert frame_mean(output, 0.1) < 12
    assert frame_mean(output, 0.75) > 35

    project.metadata["playback_loop"] = {"start": 240, "end": 960, "enabled": True}
    start, end = video_export_range_ticks(project, "loop")
    assert (start, end) == (240, 960)
    looped = tmp_path / "loop.mp4"
    export_project_video(project, looped, range_mode="loop", settings=VideoExportSettings(width=160, height=90, frame_rate=10, video_bitrate="1M"))
    assert abs(float(ffprobe_json(looped)["format"]["duration"]) - 0.75) < 0.13

    video_range = tmp_path / "video-range.mp4"
    export_project_video(project, video_range, range_mode="video", settings=VideoExportSettings(width=160, height=90, frame_rate=10, video_bitrate="1M", use_source_codecs=True))
    assert abs(float(ffprobe_json(video_range)["format"]["duration"]) - 1.0) < 0.12
    assert frame_mean(video_range, 0.1) > 35


def test_rest_mp4_export_rerenders_current_master_instead_of_reusing_stale_wav(tmp_path, monkeypatch):
    import bdf_studio.server.app as app_module
    from bdf_studio.core.project_store import ProjectStore

    store = ProjectStore(tmp_path / "projects")
    project = store.create("Fresh lyric video")
    exports = tmp_path / "exports"
    exports.mkdir()
    stale_wav = exports / "Fresh lyric video.wav"
    stale_wav.write_bytes(b"stale cached master")
    monkeypatch.setattr(app_module, "store", store)
    monkeypatch.setattr(app_module, "EXPORTS", exports)

    master_calls = []
    video_calls = []

    def fake_master_wav(target_project, output, **kwargs):
        master_calls.append((target_project.id, output))
        output.write_bytes(b"fresh master")

    def fake_mv_video(target_project, output, *, master_wav=None, **kwargs):
        video_calls.append((target_project.id, master_wav, output))
        assert master_wav is not None
        assert master_wav.read_bytes() == b"fresh master"
        output.write_bytes(b"fresh mp4")
        return output

    monkeypatch.setattr(app_module, "export_master_wav", fake_master_wav)
    monkeypatch.setattr(app_module, "export_mv_video", fake_mv_video)
    client = TestClient(app_module.app)
    response = client.get(f"/api/projects/{project.id}/export/mp4")

    assert response.status_code == 200, response.text
    assert response.content == b"fresh mp4"
    assert len(master_calls) == 1
    assert len(video_calls) == 1
    used_wav = video_calls[0][1]
    assert used_wav.parent != exports
    assert not used_wav.exists()


def test_export_video_validation_webm_and_explicit_range(tmp_path):
    with pytest.raises(ValueError, match="not supported"):
        validate_video_export_settings(VideoExportSettings(file_type="mp4", video_codec="vp9"))
    with pytest.raises(ValueError, match="resolution requires"):
        validate_video_export_settings(VideoExportSettings(width=640))
    with pytest.raises(ValueError, match="bitrates"):
        validate_video_export_settings(VideoExportSettings(video_bitrate="fast"))

    source = make_fixture_video(tmp_path / "score.webm.input.mp4", duration=0.6)
    project = Project(title="WebM export")
    import_video_clip(project, source, tmp_path / "media", 0)
    output = tmp_path / "explicit.webm"
    export_project_video(
        project,
        output,
        range_mode="whole",
        settings=VideoExportSettings(file_type="webm", video_codec="vp9", audio_codec="opus", width=160, height=90, frame_rate=10, video_bitrate="500k", audio_bitrate="96k"),
        start_ticks=0,
        end_ticks=480,
    )
    info = ffprobe_json(output)
    assert next(item for item in info["streams"] if item["codec_type"] == "video")["codec_name"] == "vp9"
    assert next(item for item in info["streams"] if item["codec_type"] == "audio")["codec_name"] == "opus"
    assert abs(float(info["format"]["duration"]) - 0.5) < 0.12


def test_export_video_api_cli_and_mcp(tmp_path, monkeypatch, capsys):
    fixture = make_fixture_video(tmp_path / "api-video.mp4", duration=0.5)
    monkeypatch.setenv("BDF_STUDIO_DATA_DIR", str(tmp_path / "data"))
    import bdf_studio.mcp_server as mcp_module
    import bdf_studio.server.app as app_module
    store_root = tmp_path / "stores"
    monkeypatch.setattr(app_module.store, "root", store_root)
    monkeypatch.setattr(mcp_module.store, "root", store_root)
    monkeypatch.setattr(app_module, "UPLOADS", tmp_path / "uploads")
    monkeypatch.setattr(app_module, "EXPORTS", tmp_path / "exports")
    client = TestClient(app_module.app)
    created = client.post("/api/projects", json={"title": "Video export API"}).json()
    project_id = created["id"]
    with fixture.open("rb") as handle:
        imported = client.post(f"/api/projects/{project_id}/video-track/import", data={"start_ticks": 0}, files={"file": ("api-video.mp4", handle, "video/mp4")})
    assert imported.status_code == 200, imported.text

    response = client.get(f"/api/projects/{project_id}/export/video", params={"range_mode": "video", "file_type": "mp4", "video_codec": "h264", "audio_codec": "aac", "width": 160, "height": 90, "frame_rate": 10})
    assert response.status_code == 200, response.text[:500]
    assert len(response.content) > 1000
    api_out = tmp_path / "api.mp4"
    api_out.write_bytes(response.content)
    assert next(item for item in ffprobe_json(api_out)["streams"] if item["codec_type"] == "video")["codec_name"] == "h264"
    bad = client.get(f"/api/projects/{project_id}/export/video", params={"file_type": "mp4", "video_codec": "vp9"})
    assert bad.status_code == 422

    from bdf_studio import cli
    cli_project = Project(title="CLI video export")
    monkeypatch.setattr(cli, "DATA", tmp_path / "cli-data")
    from bdf_studio.core.project_store import ProjectStore
    store = ProjectStore(cli.DATA / "projects")
    import_video_clip(cli_project, fixture, tmp_path / "cli-media", 0)
    store.save(cli_project)
    cli_out = tmp_path / "cli.mp4"
    cli.main(["export", cli_project.id, "video", str(cli_out), "--video-range-mode", "video", "--video-width", "160", "--video-height", "90", "--video-frame-rate", "10"])
    payload = json.loads(capsys.readouterr().out)
    assert payload["bytes"] > 1000 and cli_out.exists()

    mcp_project = Project(title="MCP video export")
    import_video_clip(mcp_project, fixture, tmp_path / "mcp-media", 0)
    mcp_module.store.save(mcp_project)
    mcp_out = tmp_path / "mcp.mp4"
    result = json.loads(mcp_module.export_video(mcp_project.id, str(mcp_out), width=160, height=90, frame_rate=10))
    assert result["bytes"] > 1000 and mcp_out.exists()
