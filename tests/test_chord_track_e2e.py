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
ARTIFACTS = ROOT / "artifacts/e2e_screenshots/chord_track_qa"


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
def test_chord_lane_editing_loop_piano_roll_and_playback(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")
    data = tmp_path / "data"
    store = ProjectStore(data / "projects")
    project = store.create("Chord Track QA")
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(data)
    env["BDF_STUDIO_PORT"] = "8805"
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = "http://127.0.0.1:8805"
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
              window.__bdfStudioOriginalStart ||= AudioBufferSourceNode.prototype.start
              const original = window.__bdfStudioOriginalStart
              AudioBufferSourceNode.prototype.start = function(when = 0, offset = 0, duration) {
                window.__bdfStudioStarts.push({ when, offset, duration, now: this.context.currentTime, length: this.buffer?.length || 0 })
                return original.call(this, when, offset, duration)
              }
            """)
            page.goto(base, wait_until="networkidle")
            page.wait_for_selector(".chord-lane canvas")
            ARTIFACTS.mkdir(parents=True, exist_ok=True)
            box = page.locator(".chord-lane canvas").bounding_box()
            assert box
            page.mouse.dblclick(box["x"] + 322, box["y"] + 30)
            page.wait_for_selector(".chord-editor-panel", timeout=5000)
            deadline = time.time() + 5
            saved = None
            while time.time() < deadline:
                saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
                if saved.get("chord_track", {}).get("clips"):
                    break
                time.sleep(0.12)
            assert saved and len(saved["chord_track"]["clips"]) == 1
            clip = saved["chord_track"]["clips"][0]
            assert len(clip["chords"]) == 4
            assert [chord["root"] for chord in clip["chords"]] == [0, 9, 5, 7]
            assert clip["duration_ticks"] == project.ppq * 4 * 4

            page.locator('select[aria-label="Chord root"]').select_option("2")
            page.locator('select[aria-label="Chord quality"]').select_option("minor7")
            page.locator('select[aria-label="Chord bass"]').select_option("5")
            deadline = time.time() + 5
            chord = None
            while time.time() < deadline:
                saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
                chord = sorted(saved["chord_track"]["clips"][0]["chords"], key=lambda item: item["start_ticks"])[0]
                if (chord["root"], chord["quality"], chord["bass_pc"]) == (2, "minor7", 5):
                    break
                time.sleep(0.12)
            assert chord and (chord["root"], chord["quality"], chord["bass_pc"]) == (2, "minor7", 5)
            page.screenshot(path=str(ARTIFACTS / "01_chord_editor.png"))

            # The built-in Loop+ chip sits at the top-right of an unlooped base clip.
            page.mouse.click(box["x"] + box["width"] - 25, box["y"] + 8)
            deadline = time.time() + 5
            while time.time() < deadline:
                saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
                if saved["chord_track"]["clips"][0]["loop_count"] >= 1:
                    break
                time.sleep(0.12)
            assert saved["chord_track"]["clips"][0]["loop_count"] >= 1
            page.screenshot(path=str(ARTIFACTS / "02_looped_chord_clip.png"))

            page.locator(".chord-lane-controls input").fill("0.55")
            page.locator(".chord-lane-controls button").click()
            deadline = time.time() + 5
            while time.time() < deadline:
                saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
                if abs(saved["chord_track"]["volume"] - 0.55) < 0.001 and saved["chord_track"]["mute"]:
                    break
                time.sleep(0.12)
            assert abs(saved["chord_track"]["volume"] - 0.55) < 0.001 and saved["chord_track"]["mute"] is True

            before = page.evaluate("""() => {
              const canvas = document.querySelector('.piano-roll-canvas')
              const ctx = canvas.getContext('2d')
              const dpr = window.devicePixelRatio || 1
              return Array.from(ctx.getImageData(Math.round(80*dpr), Math.round(40*dpr), Math.round(220*dpr), Math.round(180*dpr)).data)
            }""")
            page.locator('[aria-label="Scale background settings"]').click()
            page.locator('select[aria-label="Scale mode"]').select_option("chord")
            page.wait_for_timeout(350)
            after = page.evaluate("""() => {
              const canvas = document.querySelector('.piano-roll-canvas')
              const ctx = canvas.getContext('2d')
              const dpr = window.devicePixelRatio || 1
              return Array.from(ctx.getImageData(Math.round(80*dpr), Math.round(40*dpr), Math.round(220*dpr), Math.round(180*dpr)).data)
            }""")
            changed = sum(1 for index in range(0, len(before), 4) if before[index:index+4] != after[index:index+4])
            assert changed > 200, f"chord background did not alter enough piano-roll pixels: {changed}"
            page.screenshot(path=str(ARTIFACTS / "03_chord_background.png"))

            # Muted chords must not schedule; unmute verifies the modeled piano source is really scheduled.
            # Space on a focused button activates that button, so drop focus before using the shortcut.
            page.evaluate("document.activeElement?.blur()")
            page.keyboard.press(" ")
            page.wait_for_selector(".play-button.playing", timeout=3000)
            page.wait_for_timeout(200)
            muted_starts = page.evaluate("() => window.__bdfStudioStarts.length")
            page.keyboard.press(" ")
            page.wait_for_function("() => !document.querySelector('.play-button.playing')", timeout=3000)
            page.locator(".chord-lane-controls button").click()
            page.wait_for_timeout(200)
            page.evaluate("document.activeElement?.blur()")
            page.keyboard.press(" ")
            page.wait_for_function("expected => window.__bdfStudioStarts.length > expected", arg=muted_starts, timeout=5000)
            starts = page.evaluate("() => window.__bdfStudioStarts")
            assert len(starts) > muted_starts
            long_sources = [item for item in starts if item["length"] > 100000]
            assert long_sources, starts

            # The documented mixer exposes the same global Chord mute/volume state.
            page.locator(".mixer-toggle").click()
            page.wait_for_selector('[aria-label="Chord mixer strip"]')
            assert "Chord" in page.locator('[aria-label="Chord mixer strip"]').inner_text()
            page.locator('input[aria-label="Chord volume"]').fill("0.35")
            page.locator('[aria-label="Chord mixer strip"] button', has_text="M").click()
            deadline = time.time() + 5
            while time.time() < deadline:
                saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
                if abs(saved["chord_track"]["volume"] - 0.35) < 0.001 and saved["chord_track"]["mute"]:
                    break
                time.sleep(0.12)
            assert abs(saved["chord_track"]["volume"] - 0.35) < 0.001 and saved["chord_track"]["mute"] is True
            lane_value = float(page.locator(".chord-lane-controls input").input_value())
            assert abs(lane_value - 0.35) < 0.001
            page.screenshot(path=str(ARTIFACTS / "04_chord_mixer_strip.png"))
            page.reload(wait_until="networkidle")
            page.wait_for_selector('.chord-lane canvas')
            if not page.locator('.mixer-panel').count():
                page.locator(".mixer-toggle").click()
            page.wait_for_selector('[aria-label="Chord mixer strip"]')
            assert abs(float(page.locator('input[aria-label="Chord volume"]').input_value()) - 0.35) < 0.001
            page.locator('input[aria-label="Chord volume"]').press("End")
            page.wait_for_timeout(650)
            assert abs(float(page.locator(".chord-lane-controls input").input_value()) - 2.0) < 0.001
            assert abs(float(page.locator('input[aria-label="Chord volume"]').input_value()) - 2.0) < 0.001
            assert errors == []
            browser.close()
    finally:
        server.kill()
        server.wait(timeout=5)
