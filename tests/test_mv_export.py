"""End-to-end MV browser export, still rendering and failure-path tests."""
from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf
from PIL import Image

from bdf_studio.core.models import Note, Project, Track, TrackType
from bdf_studio.core.mv_scene import MvScene
from bdf_studio.exporters import mv_video
from bdf_studio.exporters.mv_video import (
    MvRenderError,
    export_mv_video,
    find_browser,
    frontend_dist_dir,
    render_mv_stills,
)


def _sample_project(title: str = "MV Export Test") -> Project:
    project = Project(title=title, bpm=120.0)
    track = Track(name="Lead", type=TrackType.VOCAL)
    for i, ch in enumerate(["夜", "风", "吹", "过", "窗", "台"]):
        track.add_note(Note(start_ticks=480 + i * 240, duration_ticks=210, pitch=62 + (i % 5), lyric=ch))
    project.add_track(track)
    return project


def _sample_wav(path: Path, seconds: float = 4.0, sr: int = 48000) -> Path:
    t = np.arange(int(seconds * sr)) / sr
    wave = (0.25 * np.sin(2 * np.pi * 220 * t) + 0.15 * np.sin(2 * np.pi * 440 * t)).astype(np.float32)
    sf.write(path, wave, sr)
    return path


def _has_renderer_runtime() -> bool:
    if not (frontend_dist_dir() / "mv-render.html").is_file():
        return False
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        return False
    try:
        find_browser()
        return True
    except MvRenderError:
        return False


def test_missing_frontend_dist_raises_mv_render_error(tmp_path, monkeypatch):
    empty_dist = tmp_path / "empty-dist"
    empty_dist.mkdir()
    monkeypatch.setenv("BDF_STUDIO_FRONTEND_DIST", str(empty_dist))
    wav = _sample_wav(tmp_path / "master.wav", seconds=2.0)
    with pytest.raises(MvRenderError, match="mv-render.html"):
        render_mv_stills(_sample_project(), [0.5], tmp_path / "stills", master_wav=wav)


def test_missing_browser_raises_mv_render_error(tmp_path, monkeypatch):
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "mv-render.html").write_text("<!doctype html>", encoding="utf-8")
    monkeypatch.setenv("BDF_STUDIO_FRONTEND_DIST", str(dist))
    monkeypatch.setattr(mv_video, "_browser_candidates", lambda: [tmp_path / "nonexistent-browser"])
    wav = _sample_wav(tmp_path / "master.wav", seconds=2.0)
    with pytest.raises(MvRenderError, match="no Chromium-family browser"):
        render_mv_stills(_sample_project(), [0.5], tmp_path / "stills", master_wav=wav)


@pytest.mark.skipif(not _has_renderer_runtime(), reason="requires built frontend/dist, Chromium-family browser, and ffmpeg/ffprobe")
def test_render_mv_stills_geometry_and_same_seed_determinism(tmp_path):
    project = _sample_project()
    wav = _sample_wav(tmp_path / "master.wav", seconds=4.0)
    scene = MvScene(archetype="cover_lyrics", aspect="16:9", resolution="720p", seed=17, artist="Test Artist")

    first = render_mv_stills(project, [0.8, 1.4], tmp_path / "run1", master_wav=wav, scene=scene, prefix="det")
    second = render_mv_stills(project, [0.8, 1.4], tmp_path / "run2", master_wav=wav, scene=scene, prefix="det")
    assert len(first) == 2 and len(second) == 2

    for p1, p2 in zip(first, second, strict=True):
        with Image.open(p1) as img:
            assert img.size == (1280, 720)
            arr = np.array(img.convert("RGB"))
            assert int(arr.max()) - int(arr.min()) > 30  # non-blank frame
        assert hashlib.sha256(p1.read_bytes()).hexdigest() == hashlib.sha256(p2.read_bytes()).hexdigest()


@pytest.mark.skipif(not _has_renderer_runtime(), reason="requires built frontend/dist, Chromium-family browser, and ffmpeg/ffprobe")
def test_export_mv_video_real_h264_aac_and_av_sync(tmp_path):
    project = _sample_project()
    wav = _sample_wav(tmp_path / "master.wav", seconds=4.0)
    out_mp4 = tmp_path / "mv_720p.mp4"
    scene = MvScene(archetype="kinetic", aspect="16:9", resolution="720p", fps=24, seed=7, palette="paper")

    result = export_mv_video(
        project,
        out_mp4,
        master_wav=wav,
        scene=scene,
        start_seconds=0.0,
        duration_seconds=3.0,
    )
    assert result == out_mp4 and out_mp4.is_file() and out_mp4.stat().st_size > 10_000

    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-show_streams", "-of", "json", str(out_mp4)],
        capture_output=True,
        text=True,
        check=True,
    )
    streams = json.loads(probe.stdout)["streams"]
    video = next(s for s in streams if s["codec_type"] == "video")
    audio = next(s for s in streams if s["codec_type"] == "audio")
    assert video["codec_name"] == "h264"
    assert audio["codec_name"] == "aac"
    assert (video["width"], video["height"]) == (1280, 720)
    assert abs(float(video["duration"]) - float(audio["duration"])) <= 1.0 / 24.0 + 0.005
