import os
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from bdf_studio.core.project_store import ProjectStore
from tests.browser_utils import default_browser_executable, loopback_auth_headers, show_global_lanes

ROOT = Path(__file__).resolve().parent.parent
ARTIFACTS = ROOT / "artifacts/e2e_screenshots/extended_chord_quality_qa"
EXPECTED = [
    "major", "minor", "dominant7", "major7", "minor7", "diminished", "augmented", "sus2", "sus4",
    "major6", "minor6", "half_diminished7", "diminished7", "dominant7sus4", "add9", "minor_add9",
    "dominant9", "major9", "minor9",
]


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
def test_extended_chord_quality_browser_editing_persistence_playback_and_layout(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")
    data = tmp_path / "data"
    store = ProjectStore(data / "projects")
    project = store.create("Extended Chord QA")
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(data)
    env["BDF_STUDIO_PORT"] = "8829"
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = "http://127.0.0.1:8829"
    try:
        wait_health(base)
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--autoplay-policy=no-user-gesture-required", "--mute-audio"])
            page = browser.new_page(viewport={"width": 1400, "height": 900})
            show_global_lanes(page)
            errors = []
            page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
            page.add_init_script("""
              window.__bdfStudioStarts = []
              const original = AudioBufferSourceNode.prototype.start
              AudioBufferSourceNode.prototype.start = function(when = 0, offset = 0, duration) {
                window.__bdfStudioStarts.push({ when, offset, duration, now: this.context.currentTime, length: this.buffer?.length || 0 })
                return original.call(this, when, offset, duration)
              }
            """)
            page.goto(base + "/?qa=extended-chords", wait_until="networkidle")
            page.wait_for_selector(".chord-lane canvas")
            box = page.locator(".chord-lane canvas").bounding_box()
            assert box
            page.mouse.dblclick(box["x"] + 322, box["y"] + 30)
            page.wait_for_selector(".chord-editor-panel", timeout=5000)

            deadline = time.time() + 5
            while time.time() < deadline:
                saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
                if saved.get("chord_track", {}).get("clips"):
                    break
                time.sleep(0.12)
            assert saved.get("chord_track", {}).get("clips"), "chord clip did not persist before editing"
            options = page.locator('select[aria-label="Chord quality"] option').evaluate_all("items => items.map(item => item.value)")
            assert options == EXPECTED
            page.locator('select[aria-label="Chord quality"]').select_option("minor9")
            # Since Stage 4A the project key follows the first chord (now C minor), which spells pitch class 10 as Bb.
            page.locator('.chord-bass-toggle').click()
            page.wait_for_selector('.chord-bass-keyboard')
            page.get_by_label("Bass pitch Bb").click()
            deadline = time.time() + 5
            while time.time() < deadline:
                saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
                chord = sorted(saved["chord_track"]["clips"][0]["chords"], key=lambda item: item["start_ticks"])[0]
                if chord["quality"] == "minor9" and chord["bass_pc"] == 10:
                    break
                time.sleep(0.12)
            assert chord["quality"] == "minor9" and chord["bass_pc"] == 10
            assert "Cm9/Bb" in page.locator(".chord-editor-title").inner_text()
            assert page.locator('select[aria-label="Chord bass"]').input_value() == "10"
            assert "selected" in (page.get_by_label("Bass pitch Bb").get_attribute("class") or "")
            page.get_by_label("Clear bass inversion").click()
            deadline = time.time() + 5
            while time.time() < deadline:
                saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
                chord = sorted(saved["chord_track"]["clips"][0]["chords"], key=lambda item: item["start_ticks"])[0]
                if chord["bass_pc"] is None:
                    break
                time.sleep(0.12)
            assert chord["bass_pc"] is None
            page.get_by_label("Bass pitch Bb").click()
            deadline = time.time() + 5
            while time.time() < deadline:
                saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
                chord = sorted(saved["chord_track"]["clips"][0]["chords"], key=lambda item: item["start_ticks"])[0]
                if chord["bass_pc"] == 10:
                    break
                time.sleep(0.12)
            assert chord["bass_pc"] == 10
            assert "Cm9/Bb" in page.locator(".chord-editor-title").inner_text()
            ARTIFACTS.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(ARTIFACTS / "01_extended_chord_quality.png"), full_page=True)

            # Space on a focused button activates that button, so drop focus before using the shortcut.
            page.evaluate("document.activeElement?.blur()")
            page.keyboard.press(" ")
            page.wait_for_timeout(550)
            starts = page.evaluate("() => window.__bdfStudioStarts")
            assert any(item["length"] > 100000 for item in starts), starts
            page.keyboard.press(" ")
            page.reload(wait_until="networkidle")
            page.wait_for_selector(".chord-lane canvas")
            saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
            chord = sorted(saved["chord_track"]["clips"][0]["chords"], key=lambda item: item["start_ticks"])[0]
            assert chord["quality"] == "minor9" and chord["bass_pc"] == 10

            page.set_viewport_size({"width": 760, "height": 900})
            page.wait_for_timeout(350)
            assert page.locator(".chord-lane").evaluate("el => el.scrollWidth <= el.clientWidth + 1")
            narrow_box = page.locator(".chord-lane canvas").bounding_box()
            assert narrow_box
            page.mouse.dblclick(narrow_box["x"] + 322, narrow_box["y"] + 30)
            page.wait_for_selector(".chord-editor-panel", timeout=5000)
            page.locator('.chord-bass-toggle').click()
            page.wait_for_selector('.chord-bass-keyboard')
            panel_box = page.locator('.chord-editor-panel').bounding_box()
            assert panel_box and panel_box["x"] >= 0 and panel_box["x"] + panel_box["width"] <= 760 and panel_box["y"] + panel_box["height"] <= 900
            page.screenshot(path=str(ARTIFACTS / "02_narrow_bass_keyboard_layout.png"), full_page=True)
            assert errors == []
            browser.close()
    finally:
        server.kill()
        server.wait(timeout=5)
