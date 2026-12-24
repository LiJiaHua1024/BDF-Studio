import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import numpy as np
import pytest
import soundfile as sf

from bdf_studio.core.models import AudioClip, Project, Track, TrackType
from bdf_studio.core.project_store import ProjectStore
from tests.browser_utils import default_browser_executable, loopback_auth_headers

ROOT = Path(__file__).resolve().parent.parent
ARTIFACTS = ROOT / "artifacts" / "e2e_screenshots" / "arrangement_object_snap_qa"


def unused_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def wait_health(base: str):
    deadline = time.time() + 10
    while time.time() < deadline:
        try:
            if httpx.get(f"{base}/api/health", timeout=0.5, headers=loopback_auth_headers()).status_code == 200:
                return
        except Exception:
            time.sleep(0.1)
    raise RuntimeError("server did not start")


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_arrangement_cross_track_object_snap_and_ctrl_bypass_browser(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    data = tmp_path / "data"
    data.mkdir(parents=True)
    sr = 48000
    t = np.arange(int(sr * 1.5)) / sr
    audio = np.column_stack([np.sin(2 * np.pi * 220 * t) * 0.2, np.sin(2 * np.pi * 220 * t) * 0.2]).astype(np.float32)
    wav = tmp_path / "snap-source.wav"
    sf.write(wav, audio, sr)

    project = Project(title="Arrangement Object Snap QA")
    reference_track = project.add_track(Track(name="Reference", type=TrackType.ACCOMPANIMENT, color="#2fb996"))
    moving_track = project.add_track(Track(name="Moving", type=TrackType.ACCOMPANIMENT, color="#e5a44f"))
    reference_track.clips.append(AudioClip(path=str(wav), start_ticks=1000, duration_ticks=480, label="off-grid reference"))
    moving_track.clips.append(AudioClip(path=str(wav), start_ticks=0, duration_ticks=240, label="moving"))
    store = ProjectStore(data / "projects")
    store.save(project)

    port = unused_port()
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(data)
    env["BDF_STUDIO_PORT"] = str(port)
    env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = f"http://127.0.0.1:{port}"
    try:
        wait_health(base)
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            page = browser.new_page(viewport={"width": 1400, "height": 900})
            errors = []
            page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
            page.goto(base + "/?qa=arrangement-object-snap", wait_until="networkidle")
            page.wait_for_timeout(1000)
            box = page.locator(".arrangement-view canvas").bounding_box()
            assert box

            # The moving lane is row 1. Click inside its top drag strip, then drag
            # 235px: raw movement is about 1007 ticks at 112px/beat, close to the
            # off-grid reference edge at tick 1000 but closer to that object than
            # the default 120-tick grid target at 960.
            page.mouse.move(box["x"] + 80, box["y"] + 95)
            page.mouse.down()
            page.mouse.move(box["x"] + 315, box["y"] + 95, steps=7)
            page.wait_for_timeout(120)
            guide_pixels = page.evaluate(
                """() => {
                  const canvas = document.querySelector('.arrangement-view canvas')
                  const ctx = canvas.getContext('2d')
                  const x = Math.round(64 + (1000 / 480) * 112)
                  const data = ctx.getImageData(Math.max(0, x - 1), 28, 3, 118).data
                  let count = 0
                  for (let index = 0; index < data.length; index += 4) {
                    if (data[index] < 130 && data[index + 1] > 150 && data[index + 2] > 180) count++
                  }
                  return count
                }"""
            )
            assert guide_pixels > 20, "active object snap must show a visible cyan guide before release"
            page.mouse.up()
            page.wait_for_timeout(120)
            guide_pixels_after_release = page.evaluate(
                """() => {
                  const canvas = document.querySelector('.arrangement-view canvas')
                  const ctx = canvas.getContext('2d')
                  const x = Math.round(64 + (1000 / 480) * 112)
                  const data = ctx.getImageData(Math.max(0, x - 1), 28, 3, 118).data
                  let count = 0
                  for (let index = 0; index < data.length; index += 4) {
                    if (data[index] < 130 && data[index + 1] > 150 && data[index + 2] > 180) count++
                  }
                  return count
                }"""
            )
            assert guide_pixels_after_release <= 2, "object snap guide must disappear when the drag ends"
            page.wait_for_timeout(530)
            saved = httpx.get(f"{base}/api/projects/{project.id}", timeout=4, headers=loopback_auth_headers()).json()
            moving = saved["tracks"][1]["clips"][0]
            assert moving["start_ticks"] == 1000, "cross-lane object edge must win over the default musical grid"

            # Ctrl/⌘ is a temporary exact-move bypass once the drag has started.
            page.mouse.move(box["x"] + 325, box["y"] + 95)
            page.mouse.down()
            page.keyboard.down("Control")
            page.mouse.move(box["x"] + 335, box["y"] + 95, steps=4)
            page.mouse.up()
            page.keyboard.up("Control")
            page.wait_for_timeout(650)
            saved = httpx.get(f"{base}/api/projects/{project.id}", timeout=4, headers=loopback_auth_headers()).json()
            moving = saved["tracks"][1]["clips"][0]
            assert moving["start_ticks"] == 1043, "10 CSS px at 112px/beat must become exact round(42.857)=43 ticks under Ctrl bypass"

            ARTIFACTS.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(ARTIFACTS / "01_cross_track_object_snap.png"), full_page=True)
            overflow = page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth")
            assert overflow <= 1
            serious = [error for error in errors if "/api/events" not in error and "favicon" not in error]
            assert serious == []
            browser.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=5)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait(timeout=5)
