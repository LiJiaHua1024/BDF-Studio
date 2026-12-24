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
ARTIFACTS = ROOT / "artifacts" / "e2e_screenshots" / "midi_latency_comp_qa"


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
def test_midi_latency_compensation_shifts_note_earlier_without_changing_duration(tmp_path):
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
        project = httpx.post(f"{base}/api/projects", json={"title": "MIDI Latency QA"}, headers=loopback_auth_headers()).json()

        def notes():
            return httpx.get(f"{base}/api/projects/{project['id']}", headers=loopback_auth_headers()).json()["tracks"][0].get("notes", [])

        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--autoplay-policy=no-user-gesture-required", "--mute-audio"])
            errors = []

            def record_in_fresh_project(comp_ms, title):
                proj = httpx.post(f"{base}/api/projects", json={"title": title}, headers=loopback_auth_headers()).json()
                page = browser.new_page(viewport={"width": 1400, "height": 900})
                page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
                page.add_init_script("""
                  window.localStorage.setItem('bdf_studio_record_precount_bars','0');
                  window.localStorage.setItem('bdf_studio_record_auto_punch','off');
                """)
                page.goto(base + "/?qa=midi-latency", wait_until="networkidle")
                # The app opens the newest project; verify the intended project is active before recording.
                page.wait_for_selector(".record-toggle")
                page.evaluate("value => window.localStorage.setItem('bdf_studio_record_latency_comp_ms', String(value))", comp_ms)
                page.keyboard.press("/")
                page.wait_for_timeout(100)
                page.keyboard.press("r")
                if page.locator(".record-choice-popover").count():
                    page.locator(".record-choice-popover button", has_text="MIDI").click()
                page.wait_for_selector(".record-toggle.active", timeout=4000)
                page.wait_for_timeout(500)
                page.keyboard.down("a")
                page.wait_for_timeout(220)
                page.keyboard.up("a")
                page.wait_for_timeout(120)
                page.keyboard.press("r")
                deadline = time.time() + 5
                captured = []
                while time.time() < deadline and not captured:
                    saved = httpx.get(f"{base}/api/projects/{proj['id']}", headers=loopback_auth_headers()).json()
                    captured = [note for track in saved["tracks"] for note in track.get("notes", [])]
                    if not captured:
                        time.sleep(0.12)
                assert captured, f"MIDI recording captured no notes for {title}"
                note = captured[-1]
                page.screenshot(path=str(ARTIFACTS / ("01_uncompensated.png" if comp_ms == 0 else "02_compensated.png")))
                if comp_ms == 120:
                    page.locator(".record-prefs-toggle").click()
                    assert "MIDI notes earlier" in page.locator(".recording-prefs-popover").inner_text()
                    page.screenshot(path=str(ARTIFACTS / "03_latency_preference_copy.png"))
                page.close()
                return note

            uncompensated = record_in_fresh_project(0, "MIDI Latency uncompensated")
            compensated = record_in_fresh_project(120, "MIDI Latency compensated")

            shift = uncompensated["start_ticks"] - compensated["start_ticks"]
            assert 45 <= shift <= 150, f"120ms compensation should shift the note about 96 ticks earlier at 120bpm; got {shift}"
            duration_delta = abs(uncompensated["duration_ticks"] - compensated["duration_ticks"])
            assert duration_delta <= 35, f"compensation must preserve note duration within timing noise; delta {duration_delta}"

            assert errors == []
            browser.close()
    finally:
        server.kill()
        server.wait(timeout=5)


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_fast_manual_midi_stop_cannot_leave_pending_playback_running(tmp_path):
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
    try:
        wait_health(base)
        httpx.post(f"{base}/api/projects", json={"title": "MIDI stop race QA"}, headers=loopback_auth_headers())
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--autoplay-policy=no-user-gesture-required", "--mute-audio"])
            page = browser.new_page(viewport={"width": 1400, "height": 900})
            errors = []
            page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
            page.add_init_script("""
              window.localStorage.setItem('bdf_studio_record_precount_bars','0');
              window.localStorage.setItem('bdf_studio_record_auto_punch','off');
              window.localStorage.setItem('bdf_studio_record_latency_comp_ms','0');
            """)
            page.goto(base + "/?qa=midi-stop-race", wait_until="networkidle")
            page.wait_for_selector(".record-toggle")
            page.keyboard.press("/")
            page.keyboard.press("r")
            if page.locator(".record-choice-popover").count():
                page.locator(".record-choice-popover button", has_text="MIDI").click()
            page.wait_for_selector(".record-toggle.active", timeout=4000)
            page.keyboard.press("r")
            page.wait_for_timeout(1400)
            assert page.locator(".record-toggle.active").count() == 0
            assert page.locator(".play-button.playing").count() == 0, "stopping MIDI recording during pending playback startup must cancel playback"
            page.screenshot(path=str(ARTIFACTS / "04_fast_manual_stop_no_pending_playback.png"))
            assert errors == []
            browser.close()
    finally:
        server.kill()
        server.wait(timeout=5)
