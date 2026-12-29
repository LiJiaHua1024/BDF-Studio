import os
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from bdf_studio.core.models import Project, Track, VideoClip
from bdf_studio.core.project_store import ProjectStore
from tests.browser_utils import default_browser_executable, loopback_auth_headers

ROOT = Path(__file__).resolve().parent.parent


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _wait_health(base: str) -> None:
    deadline = time.time() + 12
    while time.time() < deadline:
        try:
            if httpx.get(f"{base}/api/health", timeout=0.5, headers=loopback_auth_headers()).status_code == 200:
                return
        except Exception:
            time.sleep(0.1)
    raise RuntimeError("server did not start")


def _ffmpeg_binary() -> str:
    candidates = [
        os.environ.get("BDF_STUDIO_FFMPEG", ""),
        shutil.which("ffmpeg") or "",
        "/tmp/bdf-studio-ffmpeg-tool/static6/ffmpeg",
    ]
    for candidate in candidates:
        if candidate and Path(candidate).exists():
            return candidate
    pytest.skip("ffmpeg is required for the real video fixture")
    raise AssertionError("unreachable")


def _fixture_video(path: Path) -> Path:
    ffmpeg = _ffmpeg_binary()
    subprocess.run(
        [
            ffmpeg,
            "-y",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=320x180:rate=12:duration=2",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:sample_rate=44100:duration=2",
            "-shortest",
            "-c:v",
            "libvpx",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "libopus",
            str(path),
        ],
        check=True,
        capture_output=True,
    )
    return path


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_new_video_subwindow_receives_current_paused_transport_snapshot(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    data = tmp_path / "data"
    uploads = data / "uploads"
    uploads.mkdir(parents=True)
    video_path = _fixture_video(uploads / "transport-sync.webm")
    project = Project(title="Transport Sync QA")
    project.add_track(Track(name="Lead Vocal"))
    project.video_track.visible = True
    project.video_track.clip = VideoClip(
        path=str(video_path),
        start_ticks=0,
        duration_ticks=3840,
        duration_seconds=2.0,
        width=320,
        height=180,
        has_audio=True,
        label="transport-sync",
    )
    ProjectStore(data / "projects").save(project)

    port = _free_port()
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(data)
    env["BDF_STUDIO_PORT"] = str(port)
    env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
    server = subprocess.Popen(
        [sys.executable, "-m", "bdf_studio.server.app"],
        cwd=ROOT,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    base = f"http://127.0.0.1:{port}"
    browser = None
    try:
        _wait_health(base)
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(
                headless=True,
                executable_path=str(chrome),
                args=["--no-sandbox", "--autoplay-policy=no-user-gesture-required", "--mute-audio"],
            )
            try:
                context = browser.new_context(viewport={"width": 1400, "height": 900})
                main = context.new_page()
                errors: list[str] = []
                main.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
                main.on("pageerror", lambda err: errors.append(str(err)))
                main.goto(base, wait_until="networkidle")
                main.wait_for_selector(".arrangement-view canvas", timeout=8000)
                # Two beats into the ruler: x = 2 * 112px (the 64px label gutter was removed in Stage 4A).
                main.locator(".arrangement-view canvas").first.click(position={"x": 224, "y": 10})
                main.wait_for_timeout(250)
                assert main.locator(".position-readout strong").inner_text() == "1.3.1"

                subwindow = context.new_page()
                subwindow.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
                subwindow.on("pageerror", lambda err: errors.append(str(err)))
                subwindow.goto(f"{base}/?window=video&project={project.id}", wait_until="networkidle")
                subwindow.wait_for_selector("video", timeout=8000)
                subwindow.wait_for_timeout(900)
                state = subwindow.evaluate(
                    """() => {
                      const video = document.querySelector('video')
                      return { currentTime: video?.currentTime ?? -1, paused: video?.paused ?? true, readyState: video?.readyState ?? 0 }
                    }"""
                )
                assert state["readyState"] >= 2
                assert state["paused"] is True
                assert 0.85 <= state["currentTime"] <= 1.15
                assert not errors, errors
                context.close()
            finally:
                browser.close()
                browser = None
    finally:
        if browser is not None:
            browser.close()
        server.terminate()
        try:
            server.wait(timeout=5)
        except subprocess.TimeoutExpired:
            server.kill()
