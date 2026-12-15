import json
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from bdf_studio.core.models import Project
from bdf_studio.core.video import (
    import_video_clip,
    replace_video_clip,
    update_video_clip,
    validate_video_track,
)
from bdf_studio.exporters.video import VideoExportSettings, export_project_video
from tests.test_video_export import ffprobe_json, frame_mean
from tests.test_video_track import make_fixture_video


def test_video_clip_transform_schema_defaults_validation_and_replacement(tmp_path):
    source = make_fixture_video(tmp_path / "transform-source.mp4", duration=0.6)
    project = Project(title="Transform schema")
    clip = import_video_clip(project, source, tmp_path / "media", 0)
    assert clip.scale == pytest.approx(1.0)
    assert clip.offset_x == pytest.approx(0.0)
    assert clip.offset_y == pytest.approx(0.0)
    assert clip.fade_in_ms == 0
    assert clip.fade_out_ms == 0

    edited = update_video_clip(project, {
        "scale": 1.35,
        "offset_x": 0.2,
        "offset_y": -0.15,
        "fade_in_ms": 120,
        "fade_out_ms": 140,
    })
    assert edited.scale == pytest.approx(1.35)
    assert edited.offset_x == pytest.approx(0.2)
    assert edited.offset_y == pytest.approx(-0.15)
    assert edited.fade_in_ms == 120
    assert edited.fade_out_ms == 140

    before = edited.model_copy(deep=True)
    for patch, match in [
        ({"scale": 0.2}, "scale"),
        ({"scale": 4.2}, "scale"),
        ({"offset_x": 1.2}, "offset_x"),
        ({"offset_y": -1.2}, "offset_y"),
        ({"fade_in_ms": -1}, "fade"),
        ({"fade_in_ms": 500, "fade_out_ms": 500}, "visual fades"),
    ]:
        with pytest.raises(ValueError, match=match):
            update_video_clip(project, patch)
        assert project.video_track.clip.model_dump() == before.model_dump()

    project.video_track.clip = project.video_track.clip.model_copy(update={"scale": 0.1})
    with pytest.raises(ValueError, match="scale"):
        validate_video_track(project)
    project.video_track.clip = before

    replacement_source = make_fixture_video(tmp_path / "replacement.mp4", duration=0.4)
    replaced = replace_video_clip(project, replacement_source, tmp_path / "media")
    assert replaced.scale == pytest.approx(1.35)
    assert replaced.offset_x == pytest.approx(0.2)
    assert replaced.offset_y == pytest.approx(-0.15)
    assert replaced.fade_in_ms == 120
    assert replaced.fade_out_ms == 140


def test_video_transform_api_cli_mcp_and_stale_snapshot_merge(tmp_path, monkeypatch, capsys):
    fixture = make_fixture_video(tmp_path / "api-transform.mp4", duration=0.5)
    monkeypatch.setenv("BDF_STUDIO_DATA_DIR", str(tmp_path / "data"))
    import bdf_studio.mcp_server as mcp_module
    import bdf_studio.server.app as app_module
    store_root = tmp_path / "stores"
    monkeypatch.setattr(app_module.store, "root", store_root)
    monkeypatch.setattr(mcp_module.store, "root", store_root)
    monkeypatch.setattr(app_module, "UPLOADS", tmp_path / "uploads")
    client = TestClient(app_module.app)
    created = client.post("/api/projects", json={"title": "Video transform API"}).json()
    project_id = created["id"]
    with fixture.open("rb") as handle:
        imported = client.post(f"/api/projects/{project_id}/video-track/import", data={"start_ticks": 0}, files={"file": ("api-transform.mp4", handle, "video/mp4")})
    assert imported.status_code == 200, imported.text

    patched = client.patch(f"/api/projects/{project_id}/video-track/clip", json={
        "scale": 1.5,
        "offset_x": 0.25,
        "offset_y": -0.1,
        "fade_in_ms": 100,
        "fade_out_ms": 120,
    })
    assert patched.status_code == 200, patched.text
    payload = patched.json()["clip"]
    assert payload["scale"] == pytest.approx(1.5)
    assert payload["offset_x"] == pytest.approx(0.25)
    assert payload["fade_in_ms"] == 100
    bad = client.patch(f"/api/projects/{project_id}/video-track/clip", json={"scale": 9})
    assert bad.status_code == 422

    current_project = client.get(f"/api/projects/{project_id}").json()
    replacement_fixture = make_fixture_video(tmp_path / "server-replacement.mp4", duration=0.45)
    with replacement_fixture.open("rb") as handle:
        replaced = client.post(f"/api/projects/{project_id}/video-track/replace", files={"file": ("server-replacement.mp4", handle, "video/mp4")})
    assert replaced.status_code == 200, replaced.text
    stale = json.loads(json.dumps(current_project))
    stale["updated_at"] = current_project["updated_at"] - 5
    merged = client.put(f"/api/projects/{project_id}", json=stale)
    assert merged.status_code == 200, merged.text
    merged_clip = merged.json()["video_track"]["clip"]
    assert merged_clip["id"] == replaced.json()["clip"]["id"]
    assert merged_clip["scale"] == pytest.approx(1.5)
    assert merged_clip["offset_x"] == pytest.approx(0.25)
    assert merged_clip["fade_in_ms"] == 100

    from bdf_studio import cli
    cli_project = Project(title="CLI transform")
    monkeypatch.setattr(cli, "DATA", tmp_path / "cli-data")
    from bdf_studio.core.project_store import ProjectStore
    ProjectStore(cli.DATA / "projects").save(cli_project)
    cli.main(["video-track", cli_project.id, "import", "--path", str(fixture)])
    assert json.loads(capsys.readouterr().out)["scale"] == 1.0
    cli.main([
        "video-track", cli_project.id, "update",
        "--scale", "1.25", "--offset-x", "0.1", "--offset-y", "0.2",
        "--fade-in-ms", "80", "--fade-out-ms", "90",
    ])
    cli_payload = json.loads(capsys.readouterr().out)
    assert cli_payload["scale"] == pytest.approx(1.25)
    assert cli_payload["offset_x"] == pytest.approx(0.1)
    assert cli_payload["fade_out_ms"] == 90

    mcp_project = Project(title="MCP transform")
    import_video_clip(mcp_project, fixture, tmp_path / "mcp-media", 0)
    mcp_module.store.save(mcp_project)
    result = json.loads(mcp_module.edit_video_track(
        mcp_project.id,
        "update",
        scale=1.75,
        offset_x=-0.2,
        offset_y=0.3,
        fade_in_ms=70,
        fade_out_ms=60,
    ))
    assert result["scale"] == pytest.approx(1.75)
    assert result["offset_y"] == pytest.approx(0.3)
    assert result["fade_in_ms"] == 70


def make_red_block_video(path: Path, duration: float = 0.5) -> Path:
    subprocess.run([
        "ffmpeg", "-y", "-v", "error",
        "-f", "lavfi", "-i", f"color=c=black:size=160x90:rate=10:duration={duration}",
        "-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=44100:duration={duration}",
        "-filter_complex", "[0:v]drawbox=x=50:y=30:w=20:h=20:c=red:t=fill[v]",
        "-map", "[v]", "-map", "1:a", "-shortest", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", str(path),
    ], check=True, capture_output=True)
    return path


def red_block_bbox(path: Path, seconds: float = 0.25) -> tuple[int, int, int, int]:
    result = subprocess.run([
        "ffmpeg", "-v", "error", "-ss", str(seconds), "-i", str(path),
        "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgb24", "-",
    ], check=True, capture_output=True)
    data = result.stdout
    xs = []
    ys = []
    for y in range(90):
        for x in range(160):
            index = (y * 160 + x) * 3
            red, green, blue = data[index:index + 3]
            if red > 120 and red > green * 1.5 and red > blue * 1.5:
                xs.append(x)
                ys.append(y)
    assert xs and ys
    return min(xs), min(ys), max(xs), max(ys)


def test_transform_offset_and_scale_have_exact_canvas_semantics(tmp_path):
    source = make_red_block_video(tmp_path / "red-block.mp4")
    project = Project(title="Transform geometry")
    import_video_clip(project, source, tmp_path / "media", 0)
    settings = VideoExportSettings(width=160, height=90, frame_rate=10, video_bitrate="1M")
    baseline = tmp_path / "baseline.mp4"
    export_project_video(project, baseline, range_mode="video", settings=settings)
    base_box = red_block_bbox(baseline)
    assert base_box[0] <= 52 and base_box[2] >= 66

    update_video_clip(project, {"offset_x": 0.25, "offset_y": 0.2})
    shifted = tmp_path / "shifted.mp4"
    export_project_video(project, shifted, range_mode="video", settings=settings)
    shifted_box = red_block_bbox(shifted)
    assert abs((shifted_box[0] - base_box[0]) - 40) <= 3
    assert abs((shifted_box[1] - base_box[1]) - 18) <= 3

    update_video_clip(project, {"offset_x": 0.0, "offset_y": 0.0, "scale": 2.0})
    scaled = tmp_path / "scaled.mp4"
    export_project_video(project, scaled, range_mode="video", settings=settings)
    scaled_box = red_block_bbox(scaled)
    base_width = base_box[2] - base_box[0] + 1
    base_height = base_box[3] - base_box[1] + 1
    scaled_width = scaled_box[2] - scaled_box[0] + 1
    scaled_height = scaled_box[3] - scaled_box[1] + 1
    assert abs(scaled_width - base_width * 2) <= 7
    assert abs(scaled_height - base_height * 2) <= 7

    odd = tmp_path / "odd-request-even-output.mp4"
    export_project_video(project, odd, range_mode="video", settings=VideoExportSettings(width=161, height=91, frame_rate=10, video_bitrate="1M"))
    odd_video = next(item for item in ffprobe_json(odd)["streams"] if item["codec_type"] == "video")
    assert (odd_video["width"], odd_video["height"]) == (160, 90)


def test_export_video_transform_fades_and_stream_copy_boundary(tmp_path, monkeypatch):
    import bdf_studio.exporters.video as video_module

    source = make_fixture_video(tmp_path / "copy-source.mp4", duration=0.8)
    project = Project(title="Transform export")
    clip = import_video_clip(project, source, tmp_path / "media", 0)
    settings = VideoExportSettings(video_bitrate="1M", use_source_codecs=True)

    real_run = subprocess.run
    commands = []

    def spy(command, *args, **kwargs):
        commands.append(list(command))
        return real_run(command, *args, **kwargs)

    monkeypatch.setattr(video_module.subprocess, "run", spy)
    output = tmp_path / "default-copy.mp4"
    export_project_video(project, output, range_mode="video", settings=settings)
    final_command = next(item for item in reversed(commands) if Path(item[-1]).name == output.name)
    assert "-c:v" in final_command
    assert final_command[final_command.index("-c:v") + 1] == "copy"

    commands.clear()
    update_video_clip(project, {"scale": 1.4, "offset_x": 0.25, "fade_in_ms": 160, "fade_out_ms": 160})
    transformed = tmp_path / "transformed.mp4"
    export_project_video(project, transformed, range_mode="video", settings=settings)
    final_command = next(item for item in reversed(commands) if Path(item[-1]).name == transformed.name)
    assert final_command[final_command.index("-c:v") + 1] == "libx264"
    filter_text = final_command[final_command.index("-filter_complex") + 1]
    assert "overlay" in filter_text and "fade=t=in" in filter_text and "fade=t=out" in filter_text

    info = ffprobe_json(transformed)
    assert abs(float(info["format"]["duration"]) - 0.8) < 0.14
    early = frame_mean(transformed, 0.04)
    middle = frame_mean(transformed, 0.42)
    late = frame_mean(transformed, 0.7)
    assert middle > early * 1.35
    assert middle > late * 1.35

    untransformed = tmp_path / "untransformed.mp4"
    clip.scale = 1.0
    clip.offset_x = 0.0
    clip.offset_y = 0.0
    clip.fade_in_ms = 0
    clip.fade_out_ms = 0
    export_project_video(project, untransformed, range_mode="video", settings=settings)
    final_command = next(item for item in reversed(commands) if Path(item[-1]).name == untransformed.name)
    assert final_command[final_command.index("-c:v") + 1] == "copy"

    def rgb_frame(path: Path, seconds: float):
        result = subprocess.run([
            "ffmpeg", "-v", "error", "-ss", str(seconds), "-i", str(path),
            "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgb24", "-",
        ], check=True, capture_output=True)
        return result.stdout[:160 * 90 * 3]

    a = rgb_frame(transformed, 0.42)
    b = rgb_frame(untransformed, 0.42)
    difference = sum(abs(x - y) for x, y in zip(a, b, strict=True)) / len(a)
    assert difference > 8.0



def test_export_rejects_visual_fades_invalidated_by_tempo_change(tmp_path):
    source = make_fixture_video(tmp_path / "tempo-invalidated-fade.mp4", duration=1.0)
    project = Project(title="Tempo invalidated visual fade")
    import_video_clip(project, source, tmp_path / "media", 0)
    update_video_clip(project, {"fade_in_ms": 300, "fade_out_ms": 300})
    project.bpm = 240.0
    with pytest.raises(ValueError, match="visual fades"):
        export_project_video(project, tmp_path / "invalid.mp4", range_mode="video", settings=VideoExportSettings(width=160, height=90, video_bitrate="1M"))


def test_mid_clip_visual_fade_phase_is_preserved_for_range_export(tmp_path):
    source = make_fixture_video(tmp_path / "mid-fade.mp4", duration=1.0)
    project = Project(title="Mid clip visual fade")
    import_video_clip(project, source, tmp_path / "media", 0)
    update_video_clip(project, {"fade_in_ms": 500})
    output = tmp_path / "mid-fade-range.mp4"
    export_project_video(
        project,
        output,
        range_mode="custom",
        settings=VideoExportSettings(width=160, height=90, frame_rate=10, video_bitrate="1M"),
        start_ticks=192,
        end_ticks=672,
    )
    first = frame_mean(output, 0.01)
    fully_faded = frame_mean(output, 0.32)
    assert first > fully_faded * 0.25
    assert first < fully_faded * 0.72
