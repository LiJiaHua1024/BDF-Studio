"""End-to-end MV browser export, still rendering and failure-path tests."""
from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import urllib.parse
import urllib.request
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf
from PIL import Image

from bdf_studio.core.models import Note, Project, Track, TrackType
from bdf_studio.core.mv_scene import MV_ARCHETYPES, MvScene
from bdf_studio.core.mv_timeline import build_mv_timeline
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
@pytest.mark.parametrize("archetype", MV_ARCHETYPES)
def test_mv_frames_do_not_jump_at_syllable_and_line_boundaries(tmp_path, archetype):
    """Sampled 1 ms apart, the change across a boundary must be no bigger than the motion beside it."""
    project = Project(title="连续性", bpm=120.0)
    track = Track(name="Lead", type=TrackType.VOCAL)
    for index, ch in enumerate("夜风吹过星海为你"):
        start = 960 + index * 360 + (960 if index >= 4 else 0)
        track.add_note(Note(start_ticks=start, duration_ticks=360, pitch=60 + (index * 3) % 7, lyric=ch))
    project.add_track(track)
    wav = _sample_wav(tmp_path / "master.wav", seconds=8.0)
    lines = build_mv_timeline(project, master_wav=wav)["lines"]
    assert len(lines) == 2

    events = sorted({round(t, 4) for line in lines for word in line["words"] for t in (word["start"], word["end"])})
    offsets = (-0.0015, -0.0005, 0.0005, 0.0015)
    scene = MvScene(archetype=archetype, resolution="720p", seed=3)
    paths = render_mv_stills(project, [t + d for t in events for d in offsets], tmp_path / "frames", master_wav=wav, scene=scene)

    jumps = {}
    for n, event in enumerate(events):
        frames = [np.asarray(Image.open(p).convert("RGB"), dtype=np.int16) for p in paths[4 * n:4 * n + 4]]
        before, across, after = (int((np.abs(b - a).max(axis=2) > 20).sum()) for a, b in zip(frames, frames[1:], strict=False))
        if across - 2 * max(before, after) > 150:
            jumps[event] = (before, across, after)
    assert not jumps, f"{archetype} frames jump at {jumps}"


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


@pytest.mark.skipif(not _has_renderer_runtime(), reason="requires built frontend/dist, Chromium-family browser, and ffmpeg/ffprobe")
def test_export_mv_video_png_frame_fallback_encodes_h264_aac(tmp_path, monkeypatch):
    monkeypatch.setenv("BDF_STUDIO_MV_FORCE_FRAME_FALLBACK", "1")
    captured: dict = {}
    real_run = mv_video._run_browser_job_with_assets

    def spy(spec, files, urls, workdir, **kwargs):
        job = real_run(spec, files, urls, workdir, **kwargs)
        captured["spec"] = dict(spec)
        captured["result"] = job.result
        captured["chunks"] = len(job.chunks)
        captured["frames"] = len(job.frames)
        return job

    monkeypatch.setattr(mv_video, "_run_browser_job_with_assets", spy)
    project = _sample_project()
    wav = _sample_wav(tmp_path / "master.wav", seconds=4.0)
    out_mp4 = tmp_path / "mv_720p_fallback.mp4"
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
    assert captured["spec"]["forceFrameFallback"] is True
    assert captured["chunks"] == 0 and captured["frames"] == 72
    assert captured["result"]["encoding"] == "png_frames"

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
    assert video["pix_fmt"] == "yuv420p"
    assert (video["width"], video["height"]) == (1280, 720)
    assert abs(float(video["duration"]) - float(audio["duration"])) <= 1.0 / 24.0 + 0.005

    frame_png = tmp_path / "fallback_frame.png"
    subprocess.run(
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-ss", "1.0", "-i", str(out_mp4), "-frames:v", "1", str(frame_png)],
        capture_output=True,
        text=True,
        check=True,
    )
    with Image.open(frame_png) as img:
        pixels = np.asarray(img.convert("RGB"))
    assert int(pixels.max()) - int(pixels.min()) > 30  # non-black frame


def test_browser_launch_args_disable_sandbox_on_linux_only(tmp_path):
    linux = mv_video._browser_launch_args(
        Path("/usr/bin/chromium"),
        profile=tmp_path / "profile",
        url="http://127.0.0.1:1234/mv-render.html?job=abc",
        width=1280,
        height=720,
        platform="linux",
    )
    assert "--no-sandbox" in linux
    assert "--disable-dev-shm-usage" in linux
    assert linux[-1] == "http://127.0.0.1:1234/mv-render.html?job=abc"
    assert any(arg == f"--user-data-dir={tmp_path / 'profile'}" for arg in linux)

    windows = mv_video._browser_launch_args(
        Path("C:/Chrome/chrome.exe"),
        profile=tmp_path / "profile",
        url="http://127.0.0.1:1234/mv-render.html?job=abc",
        width=1280,
        height=720,
        platform="win32",
    )
    assert "--no-sandbox" not in windows
    assert "--disable-dev-shm-usage" not in windows

    macos = mv_video._browser_launch_args(
        Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
        profile=tmp_path / "profile",
        url="http://127.0.0.1:1234/mv-render.html?job=abc",
        width=1280,
        height=720,
        platform="darwin",
    )
    assert "--no-sandbox" not in macos
    assert "--disable-dev-shm-usage" not in macos


def test_browser_early_exit_error_keeps_sanitized_stderr_summary(tmp_path, monkeypatch):
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "mv-render.html").write_text("<!doctype html>", encoding="utf-8")
    monkeypatch.setattr(mv_video, "frontend_dist_dir", lambda: dist)
    fake_browser = tmp_path / "chromium"
    fake_browser.write_text("", encoding="utf-8")
    monkeypatch.setattr(mv_video, "find_browser", lambda: fake_browser)

    workdir = tmp_path / "work"
    workdir.mkdir()
    home = str(Path.home())
    captured: dict = {}

    class _FakeProc:
        pid = 424242
        returncode = 6

        def __init__(self, args, **kwargs):
            captured["args"] = args
            stderr = kwargs.get("stderr")
            lines = [
                f"[1234:1:ERROR:ozone_platform_x11.cc] Missing X server; user data {home}\\secret\\profile",
                f"FATAL:zygote_host_impl_linux.cc] Running as root without --no-sandbox is not supported: {workdir / 'profile-xyz'}",
                b"",
            ]
            stderr.write((lines[0] + "\n" + lines[1] + "\n").encode("utf-8"))
            stderr.flush()

        def poll(self):
            return 6

        def kill(self):
            return None

        def wait(self, timeout=None):
            return 6

    monkeypatch.setattr(mv_video.subprocess, "Popen", lambda args, **kwargs: _FakeProc(args, **kwargs))

    with pytest.raises(MvRenderError) as excinfo:
        mv_video._run_browser_job(
            {"width": 640, "height": 360},
            {},
            workdir,
            idle_timeout=5.0,
        )
    message = str(excinfo.value)
    assert "browser exited early with code 6" in message
    assert "browser stderr (sanitized tail):" in message
    assert "without --no-sandbox is not supported" in message
    assert home not in message
    assert "secret" not in message
    assert str(workdir) not in message
    # The real browser stderr log is kept next to the job workdir for later inspection.
    log_path = workdir / "browser_stderr.log"
    assert log_path.is_file() and "zygote_host_impl_linux.cc" in log_path.read_text(encoding="utf-8")


class _FakeJobBrowserProc:
    """Answers the job like the MV page does: posts a renderer error or a done result."""

    pid = 424243
    returncode = 0

    def __init__(self, args, *, error: bytes | None = None):
        parsed = urllib.parse.urlsplit(args[-1])
        token = urllib.parse.parse_qs(parsed.query)["job"][0]
        base = f"http://127.0.0.1:{parsed.port}/job/{token}"
        path, payload = ("error", error) if error is not None else ("done", b'{"ok": true}')
        request = urllib.request.Request(f"{base}/{path}", data=payload, method="POST")
        with urllib.request.urlopen(request, timeout=10) as response:
            response.read()

    def poll(self):
        return 0

    def kill(self):
        return None

    def wait(self, timeout=None):
        return 0


def test_browser_launch_args_software_gl_uses_swiftshader(tmp_path):
    hardware = mv_video._browser_launch_args(
        Path("/usr/bin/chromium"),
        profile=tmp_path / "profile",
        url="http://127.0.0.1:1234/mv-render.html?job=abc",
        width=1280,
        height=720,
        platform="linux",
        software_gl=False,
    )
    assert "--enable-unsafe-swiftshader" not in hardware
    assert "--use-gl=angle" not in hardware
    assert "--use-angle=swiftshader" not in hardware

    software = mv_video._browser_launch_args(
        Path("/usr/bin/chromium"),
        profile=tmp_path / "profile",
        url="http://127.0.0.1:1234/mv-render.html?job=abc",
        width=1280,
        height=720,
        platform="linux",
        software_gl=True,
    )
    assert "--use-gl=angle" in software
    assert "--use-angle=swiftshader" in software
    assert "--enable-unsafe-swiftshader" in software
    assert software[-1] == "http://127.0.0.1:1234/mv-render.html?job=abc"


def test_browser_job_retries_once_with_software_gl_when_webgl2_unavailable(tmp_path, monkeypatch):
    monkeypatch.delenv("BDF_STUDIO_MV_SOFTWARE_GL", raising=False)
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "mv-render.html").write_text("<!doctype html>", encoding="utf-8")
    monkeypatch.setattr(mv_video, "frontend_dist_dir", lambda: dist)
    fake_browser = tmp_path / "chromium"
    fake_browser.write_text("", encoding="utf-8")
    monkeypatch.setattr(mv_video, "find_browser", lambda: fake_browser)

    workdir = tmp_path / "work"
    workdir.mkdir()
    state = {"fail_with": b"WebGL2 is not available"}
    software_flags: list[bool] = []

    def fake_popen(args, **kwargs):
        software_flags.append("--enable-unsafe-swiftshader" in args)
        return _FakeJobBrowserProc(args, error=None if software_flags[-1] else state["fail_with"])

    monkeypatch.setattr(mv_video.subprocess, "Popen", fake_popen)

    job = mv_video._run_browser_job({"width": 640, "height": 360}, {}, workdir, idle_timeout=5.0)
    assert job.result == {"ok": True}
    assert software_flags == [False, True]
    assert (workdir / "browser_stderr.log").is_file()

    # Any other renderer error must surface as-is without a software-GL retry.
    software_flags.clear()
    state["fail_with"] = b"shader link failed"
    with pytest.raises(MvRenderError, match="MV renderer failed: shader link failed"):
        mv_video._run_browser_job({"width": 640, "height": 360}, {}, workdir, idle_timeout=5.0)
    assert software_flags == [False]

    # The opt-in environment flag starts on the SwiftShader path without a first hardware attempt.
    software_flags.clear()
    monkeypatch.setenv("BDF_STUDIO_MV_SOFTWARE_GL", "1")
    state["fail_with"] = b"WebGL2 is not available"
    job = mv_video._run_browser_job({"width": 640, "height": 360}, {}, workdir, idle_timeout=5.0)
    assert job.result == {"ok": True}
    assert software_flags == [True]

def test_browser_job_accepts_png_frame_uploads_and_cleanup_removes_them(tmp_path, monkeypatch):
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "mv-render.html").write_text("<!doctype html>", encoding="utf-8")
    monkeypatch.setattr(mv_video, "frontend_dist_dir", lambda: dist)
    fake_browser = tmp_path / "chromium"
    fake_browser.write_text("", encoding="utf-8")
    monkeypatch.setattr(mv_video, "find_browser", lambda: fake_browser)
    workdir = tmp_path / "work"
    workdir.mkdir()
    payload = b"\x89PNG\r\n\x1a\nframe-bytes"

    class _FramePostingProc:
        pid = 424244
        returncode = 0

        def __init__(self, args, **kwargs):
            parsed = urllib.parse.urlsplit(args[-1])
            token = urllib.parse.parse_qs(parsed.query)["job"][0]
            base = f"http://127.0.0.1:{parsed.port}/job/{token}"
            for path, data in (("frame/3", payload), ("done", b'{"frames": 4, "encoding": "png_frames"}')):
                request = urllib.request.Request(f"{base}/{path}", data=data, method="POST")
                with urllib.request.urlopen(request, timeout=10) as response:
                    response.read()

        def poll(self):
            return 0

        def kill(self):
            return None

        def wait(self, timeout=None):
            return 0

    monkeypatch.setattr(mv_video.subprocess, "Popen", lambda args, **kwargs: _FramePostingProc(args, **kwargs))
    job = mv_video._run_browser_job({"width": 640, "height": 360}, {}, workdir, idle_timeout=5.0)
    assert job.result == {"frames": 4, "encoding": "png_frames"}
    assert job.frames == {3: workdir / "frame_000003.png"}
    assert (workdir / "frame_000003.png").read_bytes() == payload

    keep = workdir / "master.wav"
    keep.write_bytes(b"input")
    (workdir / "still_0000.png").write_bytes(b"still")
    (workdir / "chunk_000000.h264").write_bytes(b"chunk")
    mv_video._clear_render_fragments(workdir)
    assert keep.is_file()
    assert not list(workdir.glob("frame_*.png"))
    assert not list(workdir.glob("still_*.png"))
    assert not list(workdir.glob("chunk_*.h264"))


def test_export_mv_video_rejects_incomplete_png_frame_sequence(tmp_path, monkeypatch):
    project = _sample_project()
    wav = _sample_wav(tmp_path / "master.wav", seconds=4.0)
    frame = tmp_path / "frame_000000.png"
    frame.write_bytes(b"\x89PNG\r\n\x1a\n")

    class _PartialJob:
        chunks: dict = {}
        frames = {0: frame}

    monkeypatch.delenv("BDF_STUDIO_MV_FORCE_FRAME_FALLBACK", raising=False)
    monkeypatch.setattr(mv_video, "_run_browser_job_with_assets", lambda *a, **k: _PartialJob())
    scene = MvScene(archetype="kinetic", aspect="16:9", resolution="720p", fps=24, seed=7, palette="paper")
    with pytest.raises(MvRenderError, match="PNG frames"):
        export_mv_video(
            project,
            tmp_path / "mv.mp4",
            master_wav=wav,
            scene=scene,
            start_seconds=0.0,
            duration_seconds=1.0,
        )

