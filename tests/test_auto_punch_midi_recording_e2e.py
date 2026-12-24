import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from tests.browser_utils import default_browser_executable, loopback_auth_headers

ROOT = Path(__file__).resolve().parent.parent
ARTIFACTS = ROOT / "artifacts/e2e_screenshots/auto_punch_midi_qa"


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
def test_auto_punch_midi_clips_note_to_loop_range_and_playback_continues(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(tmp_path / "data")
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    env["BDF_STUDIO_PORT"] = str(port)
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = f"http://127.0.0.1:{port}"
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    try:
        wait_health(base)
        project = httpx.post(f"{base}/api/projects", json={"title": "Auto Punch MIDI QA"}, headers=loopback_auth_headers()).json()
        project["metadata"] = {"playback_loop": {"start": 1920, "end": 3840, "enabled": True}}
        response = httpx.put(f"{base}/api/projects/{project['id']}", json=project, headers=loopback_auth_headers())
        assert response.status_code == 200, response.text
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--autoplay-policy=no-user-gesture-required", "--mute-audio"])
            page = browser.new_page(viewport={"width": 1400, "height": 900})
            errors = []
            page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
            page.add_init_script("""
              window.localStorage.setItem('bdf_studio_record_precount_bars','0');
              window.localStorage.setItem('bdf_studio_record_auto_punch','on');
            """)
            page.goto(base, wait_until="networkidle")
            page.wait_for_selector(".record-toggle")
            page.keyboard.press("/")
            page.wait_for_timeout(120)
            page.keyboard.press("r")
            page.wait_for_selector(".record-choice-popover")
            page.locator(".record-choice-popover button", has_text="MIDI").click()
            page.wait_for_selector(".record-toggle.active", timeout=4000)
            page.wait_for_timeout(950)
            page.keyboard.down("a")
            deadline = time.time() + 6
            while time.time() < deadline and page.locator(".record-toggle.active").count():
                page.wait_for_timeout(100)
            assert page.locator(".record-toggle.active").count() == 0, "automatic punch-out did not finish MIDI capture"
            assert page.locator(".play-button.playing").count() == 1, "MIDI punch-out incorrectly stopped playback"
            first_position = page.locator(".position-readout span").inner_text()
            page.wait_for_timeout(350)
            assert page.locator(".position-readout span").inner_text() != first_position
            page.keyboard.up("a")

            deadline = time.time() + 5
            notes = []
            while time.time() < deadline and not notes:
                saved = httpx.get(f"{base}/api/projects/{project['id']}", headers=loopback_auth_headers()).json()
                notes = saved["tracks"][0].get("notes", [])
                if not notes:
                    time.sleep(0.2)
            assert notes, "automatic MIDI punch captured no notes"
            assert len(notes) == 1
            assert notes[0]["start_ticks"] == 1920
            assert notes[0]["duration_ticks"] == 1920

            page.locator("button[title='Stop']").click()
            page.wait_for_timeout(250)
            page.keyboard.press("r")
            if page.locator(".record-choice-popover").count():
                page.locator(".record-choice-popover button", has_text="MIDI").click()
            page.wait_for_selector(".record-toggle.active", timeout=4000)
            page.wait_for_timeout(500)
            page.keyboard.press("r")
            page.wait_for_timeout(300)
            assert page.locator(".record-toggle.active").count() == 0
            assert page.locator(".play-button.playing").count() == 0, "manual MIDI stop must still stop capture and playback together"
            page.screenshot(path=str(ARTIFACTS / "01_auto_punch_midi.png"))
            assert errors == []
            browser.close()
    finally:
        server.kill()
        server.wait(timeout=5)
