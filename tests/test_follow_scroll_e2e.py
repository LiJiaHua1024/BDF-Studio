import os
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
ARTIFACTS = ROOT / "artifacts/e2e_screenshots/follow_scroll_qa"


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
def test_manual_horizontal_scroll_suspends_follow_until_next_playback(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    data = tmp_path / "data"
    audio = data / "fixture.wav"
    data.mkdir(parents=True)
    sr = 48000
    t = np.arange(sr * 12) / sr
    sf.write(audio, (0.1 * np.sin(2 * np.pi * 220 * t)).astype(np.float32), sr)
    project = Project(title="Follow Scroll QA")
    project.add_track(Track(name="Lead Vocal"))
    bgm = project.add_track(Track(name="BGM", type=TrackType.ACCOMPANIMENT, color="#2fb996"))
    bgm.clips.append(AudioClip(path=str(audio), start_ticks=0, duration_ticks=19200, label="fixture"))
    ProjectStore(data / "projects").save(project)

    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(data)
    env["BDF_STUDIO_PORT"] = "8798"
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = "http://127.0.0.1:8798"
    try:
        wait_health(base)
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--autoplay-policy=no-user-gesture-required", "--mute-audio"])
            page = browser.new_page(viewport={"width": 1400, "height": 900})
            errors = []
            page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
            page.goto(base, wait_until="networkidle")
            page.wait_for_selector(".arrangement-view canvas")
            follow = page.locator('button[title="Follow playhead during playback"]')
            assert "active" in (follow.get_attribute("class") or "")
            box = page.locator(".arrangement-view canvas").bounding_box()
            assert box
            x0, y0 = box["x"], box["y"]

            # Manual scrolling while stopped is ordinary navigation and must not disable follow.
            page.mouse.move(x0 + 420, y0 + 30)
            page.mouse.wheel(240, 0)
            page.wait_for_timeout(150)
            assert "active" in (follow.get_attribute("class") or "")

            # Seek near the arrangement's right edge, then start playback.
            page.mouse.click(x0 + 560, y0 + 10)
            page.wait_for_timeout(100)
            page.keyboard.press("Space")
            page.wait_for_selector(".play-button.playing", timeout=5000)
            assert "active" in (follow.get_attribute("class") or "")

            # A horizontal wheel gesture during playback suspends follow; it must not snap back afterward.
            page.mouse.move(x0 + 420, y0 + 30)
            page.mouse.wheel(-480, 0)
            page.wait_for_timeout(120)
            assert "active" not in (follow.get_attribute("class") or "")
            page.wait_for_timeout(1200)
            assert "active" not in (follow.get_attribute("class") or "")
            ARTIFACTS.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(ARTIFACTS / "01_follow_suspended.png"))

            # Zooming while playing is navigation scale, not manual scrolling, and must not suspend follow.
            page.keyboard.press("Space")
            page.wait_for_timeout(250)
            page.keyboard.press("Space")
            page.wait_for_selector(".play-button.playing", timeout=5000)
            page.mouse.move(x0 + 420, y0 + 30)
            page.keyboard.down("Control")
            page.mouse.wheel(0, -240)
            page.keyboard.up("Control")
            page.wait_for_timeout(150)
            assert "active" in (follow.get_attribute("class") or "")

            # Starting playback again clears the one-playback suspension.
            page.keyboard.press("Space")
            page.wait_for_timeout(250)
            page.keyboard.press("Space")
            page.wait_for_selector(".play-button.playing", timeout=5000)
            assert "active" in (follow.get_attribute("class") or "")
            page.screenshot(path=str(ARTIFACTS / "02_follow_resumed.png"))
            assert errors == []
            browser.close()
    finally:
        server.kill()
        server.wait(timeout=5)
