import os
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from tests.browser_utils import default_browser_executable, loopback_auth_headers

ROOT = Path(__file__).resolve().parent.parent
ARTIFACTS = ROOT / "artifacts/e2e_screenshots/transport_semantics_qa"


def wait_health(base: str):
    deadline = time.time() + 10
    while time.time() < deadline:
        try:
            if httpx.get(f"{base}/api/health", timeout=0.5, headers=loopback_auth_headers()).status_code == 200:
                return
        except Exception:
            time.sleep(0.1)
    raise RuntimeError("server did not start")


def read_position(page):
    text = page.locator(".position-readout strong").inner_text()
    bar, beat, subdivision = [int(part) for part in text.split(".")]
    return (bar - 1) * 1920 + (beat - 1) * 480 + (subdivision - 1) * 120


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_ace_transport_return_continue_back_to_start_semantics(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(tmp_path / "data")
    env["BDF_STUDIO_PORT"] = "8795"
    server = subprocess.Popen(
        [sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    base = "http://127.0.0.1:8795"
    try:
        wait_health(base)
        httpx.post(f"{base}/api/projects", json={"title": "Transport Semantics QA"}, headers=loopback_auth_headers())
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--autoplay-policy=no-user-gesture-required", "--mute-audio"])
            page = browser.new_page(viewport={"width": 1400, "height": 900})
            errors = []
            page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
            page.goto(base, wait_until="networkidle")
            page.wait_for_selector(".arrangement-view canvas")
            canvas = page.locator(".arrangement-view canvas").first

            # Ruler x=112 is beat 2/tick 480 with the default 112px-per-beat viewport.
            canvas.click(position={"x": 112, "y": 10})
            page.wait_for_timeout(180)
            assert read_position(page) == 480

            page.keyboard.press("Space")
            page.wait_for_timeout(2400)
            moving = read_position(page)
            assert page.locator(".play-button.playing").count() == 1
            assert moving > 480
            page.keyboard.press("Space")
            page.wait_for_timeout(180)
            assert read_position(page) == 480

            # Shift+Space is the documented continue control: stopping leaves the paused position.
            page.keyboard.press("Shift+Space")
            page.wait_for_timeout(700)
            page.keyboard.press("Shift+Space")
            page.wait_for_timeout(180)
            paused = read_position(page)
            assert paused > 480
            page.screenshot(path=str(ARTIFACTS / "01_shift_space_paused.png")) if ARTIFACTS.mkdir(parents=True, exist_ok=True) is None else None

            # A normal Space start still uses the original playback anchor rather than the paused continuation point.
            page.keyboard.press("Space")
            page.wait_for_timeout(260)
            assert read_position(page) < paused + 240
            page.keyboard.press("Space")
            page.wait_for_timeout(180)
            assert read_position(page) == 480

            # Relocating the marker creates a new anchor.
            canvas.click(position={"x": 224, "y": 10})
            page.wait_for_timeout(180)
            assert read_position(page) == 960
            page.keyboard.press("Space")
            page.wait_for_timeout(500)
            page.keyboard.press("Space")
            page.wait_for_timeout(180)
            assert read_position(page) == 960

            page.locator(".back-start-button").click()
            page.wait_for_timeout(180)
            assert read_position(page) == 0
            canvas.click(position={"x": 224, "y": 10})
            page.wait_for_timeout(120)
            page.keyboard.press("Enter")
            page.wait_for_timeout(180)
            assert read_position(page) == 0
            page.screenshot(path=str(ARTIFACTS / "02_transport_final.png"))
            assert errors == []
            browser.close()
    finally:
        server.kill()
        server.wait(timeout=5)
