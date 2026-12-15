import json
import subprocess
from pathlib import Path

import numpy as np
import pytest

from bdf_studio.core.audio import write_wav
from bdf_studio.core.models import Note, Project, Track, TrackType
from bdf_studio.exporters.master import (
    export_lyrics_video,
    karaoke_style_settings,
    karaoke_video_geometry,
    render_lyrics_cover_frame,
)
from tests.test_video_export import ffprobe_json


def lyric_project(template_metadata: dict) -> Project:
    project = Project(title="M4.4 Templates")
    track = Track(name="Lead", type=TrackType.VOCAL)
    track.add_note(Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="你"))
    track.add_note(Note(start_ticks=480, duration_ticks=480, pitch=62, lyric="好"))
    project.add_track(track)
    project.metadata["karaoke_style"] = template_metadata
    return project


def sine_wav(path: Path, seconds: float = 1.0, sr: int = 24000) -> Path:
    t = np.arange(int(sr * seconds), dtype=np.float32) / sr
    write_wav(path, 0.45 * np.sin(2 * np.pi * 440 * t), sr)
    return path


def test_karaoke_template_geometry_and_style_boundaries():
    project = lyric_project({})
    assert karaoke_video_geometry(project) == (1920, 1080)
    project.metadata["karaoke_style"] = {"aspect_ratio": "9:16"}
    assert karaoke_video_geometry(project) == (1080, 1920)
    project.metadata["karaoke_style"] = {
        "aspect_ratio": "bad",
        "primary_color": "red",
        "accent_color": "#12ab34",
        "background_effect": "vinyl",
    }
    style = karaoke_style_settings(project)
    assert style["aspect_ratio"] == "16:9"
    assert style["primary_color"] == "#151a2a"
    assert style["accent_color"] == "#12ab34"
    assert style["background_effect"] == "vinyl"


@pytest.mark.parametrize("template", [
    {"background_effect": "minimal_card", "scene_template": "minimal-lyric-card"},
    {"background_effect": "vertical_card", "scene_template": "vertical-karaoke", "aspect_ratio": "9:16"},
    {"background_effect": "vinyl", "scene_template": "vinyl-spectrum", "visualizer": "off"},
    {"background_effect": "stage_pulse", "scene_template": "live-stage-pulse", "visualizer": "off"},
])
def test_required_zero_copyright_templates_render_real_video(tmp_path, template):
    project = lyric_project({**template, "show_title": True, "show_brand": True})
    wav = sine_wav(tmp_path / f"{template['scene_template']}.wav", seconds=0.7)
    output = tmp_path / f"{template['scene_template']}.mp4"
    export_lyrics_video(project, wav, output)
    assert output.exists() and output.stat().st_size > 1000
    info = ffprobe_json(output)
    video = next(item for item in info["streams"] if item["codec_type"] == "video")
    audio = next(item for item in info["streams"] if item["codec_type"] == "audio")
    expected = (1080, 1920) if template.get("aspect_ratio") == "9:16" else (1920, 1080)
    assert (video["width"], video["height"]) == expected
    assert float(info["format"]["duration"]) > 0.45
    assert audio["codec_name"] == "aac"
    volume = subprocess.run([
        "ffmpeg", "-v", "info", "-i", str(output), "-af", "volumedetect", "-f", "null", "-",
    ], capture_output=True, text=True, encoding="utf-8", errors="replace")
    assert "mean_volume" in volume.stderr and "-91.0 dB" not in volume.stderr


def test_cover_frame_preview_is_real_rendered_png(tmp_path):
    project = lyric_project({"background_effect": "minimal_card", "scene_template": "minimal-lyric-card"})
    wav = sine_wav(tmp_path / "cover.wav", seconds=1.0)
    output = tmp_path / "cover.png"
    render_lyrics_cover_frame(project, wav, output)
    data = output.read_bytes()
    assert data.startswith(b"\x89PNG\r\n\x1a\n")
    probe = subprocess.run([
        "ffprobe", "-v", "error", "-print_format", "json", "-show_streams", str(output),
    ], check=True, capture_output=True, text=True, encoding="utf-8")
    stream = json.loads(probe.stdout)["streams"][0]
    assert (stream["width"], stream["height"]) == (480, 270)
    assert output.stat().st_size > 2000


def test_vertical_cover_frame_preview_geometry(tmp_path):
    project = lyric_project({"background_effect": "vertical_card", "aspect_ratio": "9:16", "scene_template": "vertical-karaoke"})
    wav = sine_wav(tmp_path / "cover-vertical.wav", seconds=1.0)
    output = tmp_path / "cover-vertical.png"
    render_lyrics_cover_frame(project, wav, output)
    probe = subprocess.run([
        "ffprobe", "-v", "error", "-print_format", "json", "-show_streams", str(output),
    ], check=True, capture_output=True, text=True, encoding="utf-8")
    stream = json.loads(probe.stdout)["streams"][0]
    assert (stream["width"], stream["height"]) == (270, 480)



def _rgba_bytes(path: Path) -> bytes:
    result = subprocess.run([
        "ffmpeg", "-v", "error", "-i", str(path), "-f", "rawvideo", "-pix_fmt", "rgba", "-",
    ], check=True, capture_output=True)
    return result.stdout


@pytest.mark.parametrize("effect", ["vinyl", "stage_pulse"])
def test_audio_reactive_template_pixels_differ_from_silence(tmp_path, effect):
    project = lyric_project({"background_effect": effect, "visualizer": "off", "scene_template": effect})
    tone = tmp_path / f"{effect}-tone.wav"
    sr = 24000
    t = np.arange(sr, dtype=np.float32) / sr
    harmonic_mix = np.zeros_like(t)
    for index, frequency in enumerate((180, 320, 560, 880, 1320, 2100, 3300, 5100)):
        harmonic_mix += (0.07 + 0.015 * (index % 2)) * np.sin(2 * np.pi * frequency * t)
    write_wav(tone, harmonic_mix, sr)
    silence = tmp_path / f"{effect}-silence.wav"
    write_wav(silence, np.zeros(sr, dtype=np.float32), sr)
    tone_png = tmp_path / f"{effect}-tone.png"
    silence_png = tmp_path / f"{effect}-silence.png"
    render_lyrics_cover_frame(project, tone, tone_png)
    render_lyrics_cover_frame(project, silence, silence_png)
    tone_pixels = _rgba_bytes(tone_png)
    silence_pixels = _rgba_bytes(silence_png)
    assert len(tone_pixels) == len(silence_pixels)
    changed = sum(1 for index in range(0, len(tone_pixels), 4) if max(abs(tone_pixels[index + channel] - silence_pixels[index + channel]) for channel in range(3)) > 12)
    total = len(tone_pixels) // 4
    assert changed / total > 0.01


def test_cover_frame_rest_endpoint_uses_unpersisted_style_draft(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    import bdf_studio.server.app as app_module
    from bdf_studio.core.project_store import ProjectStore

    store = ProjectStore(tmp_path / "projects")
    project = lyric_project({"background_effect": "clean", "aspect_ratio": "16:9"})
    store.save(project)
    monkeypatch.setattr(app_module, "store", store)
    client = TestClient(app_module.app)
    response = client.post(f"/api/projects/{project.id}/export/lyrics-cover-frame", json={
        "karaoke_style": {
            "background_effect": "vertical_card",
            "aspect_ratio": "9:16",
            "scene_template": "vertical-karaoke",
        },
    })
    assert response.status_code == 200, response.text
    assert response.content.startswith(b"\x89PNG\r\n\x1a\n")
    png = tmp_path / "endpoint-cover.png"
    png.write_bytes(response.content)
    probe = subprocess.run([
        "ffprobe", "-v", "error", "-print_format", "json", "-show_streams", str(png),
    ], check=True, capture_output=True, text=True, encoding="utf-8")
    stream = json.loads(probe.stdout)["streams"][0]
    assert (stream["width"], stream["height"]) == (270, 480)
    persisted = store.get(project.id)
    assert persisted.metadata["karaoke_style"]["background_effect"] == "clean"



def test_cover_frame_rest_endpoint_handles_empty_project(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    import bdf_studio.server.app as app_module
    from bdf_studio.core.project_store import ProjectStore

    store = ProjectStore(tmp_path / "projects")
    project = Project(title="Empty cover")
    store.save(project)
    monkeypatch.setattr(app_module, "store", store)
    client = TestClient(app_module.app)
    response = client.post(f"/api/projects/{project.id}/export/lyrics-cover-frame", json={"karaoke_style": {}})
    assert response.status_code == 200, response.text
    assert response.content.startswith(b"\x89PNG\r\n\x1a\n")
