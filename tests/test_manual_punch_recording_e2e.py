import os
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from tests.browser_utils import default_browser_executable, loopback_auth_headers

ROOT = Path(__file__).resolve().parent.parent
ARTIFACTS = ROOT / "artifacts/e2e_screenshots/manual_punch_recording_qa"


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
def test_manual_punch_in_during_playback_uses_moving_playhead(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(tmp_path / "data")
    env["BDF_STUDIO_PORT"] = "8803"
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = "http://127.0.0.1:8803"
    try:
        wait_health(base)
        project = httpx.post(f"{base}/api/projects", json={"title": "Manual Punch QA"}, headers=loopback_auth_headers()).json()
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=[
                "--no-sandbox", "--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream", "--autoplay-policy=no-user-gesture-required", "--mute-audio",
            ])
            page = browser.new_page(viewport={"width": 1400, "height": 900}, locale="en-US")
            errors = []
            page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
            page.add_init_script("window.localStorage.setItem('bdf_studio_record_precount_bars','0'); window.localStorage.setItem('bdf_studio_record_latency_comp_ms','0')")
            page.goto(base, wait_until="networkidle")
            page.wait_for_selector(".play-button")

            def transport_seconds():
                text = page.locator(".position-readout span").inner_text()
                minutes, seconds = text.split(":")
                return int(minutes) * 60 + float(seconds)

            def saved():
                return httpx.get(f"{base}/api/projects/{project['id']}", headers=loopback_auth_headers()).json()

            page.locator(".play-button").click()
            deadline = time.time() + 5
            while time.time() < deadline and transport_seconds() <= 1.0:
                page.wait_for_timeout(100)
            assert transport_seconds() > 1.0
            before_punch = transport_seconds()
            page.keyboard.press("r")
            page.wait_for_selector(".record-choice-popover")
            page.locator(".record-choice-popover button", has_text="Audio").click()
            page.wait_for_selector(".record-toggle.active", timeout=5000)
            after_capture_start = transport_seconds()

            page.wait_for_timeout(1050)
            page.keyboard.press("r")
            page.wait_for_timeout(250)
            assert page.locator(".record-toggle.active").count() == 0
            assert page.locator(".play-button.playing").count() == 0
            stopped_at = transport_seconds()
            assert abs(stopped_at) < 0.08
            page.wait_for_timeout(1200)
            assert abs(transport_seconds() - stopped_at) < 0.08

            deadline = time.time() + 6
            clip = None
            while time.time() < deadline and clip is None:
                for track in saved()["tracks"]:
                    if track["clips"]:
                        clip = track["clips"][0]
                        break
                if clip is None:
                    time.sleep(0.2)
            assert clip, "recording did not import an arrangement clip"
            start_tick = clip["start_ticks"]
            # 120 BPM => 960 ticks/sec (two beats per second at 480 PPQ). Capture must begin at the moving punch-in
            # position, not at the original zero playback anchor. Bounds include
            # permission/getUserMedia and transport-readout rounding latency.
            assert start_tick > 200
            assert before_punch * 960 - 160 <= start_tick <= after_capture_start * 960 + 240
            assert clip["duration_ticks"] is None or clip["duration_ticks"] > 0
            assert clip["path"].lower().endswith(".wav")
            ARTIFACTS.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(ARTIFACTS / "01_manual_punch_recording.png"))
            assert errors == []
            browser.close()
    finally:
        server.kill()
        server.wait(timeout=5)
