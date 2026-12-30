import json
import os
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from tests.browser_utils import default_browser_executable, loopback_auth_headers

ROOT = Path(__file__).resolve().parent.parent
ARTIFACTS = ROOT / "artifacts/e2e_screenshots/vocal_note_mover_qa"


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
def test_vocal_note_mover_creation_workflow(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(tmp_path / "data")
    env["BDF_STUDIO_PORT"] = "8853"
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = "http://127.0.0.1:8853"
    try:
        wait_health(base)
        project = httpx.post(f"{base}/api/projects", json={"title": "Vocal Note Mover QA"}, headers=loopback_auth_headers()).json()
        track = next(item for item in project["tracks"] if item["type"] == "vocal")

        def state_notes():
            state = httpx.get(f"{base}/api/projects/{project['id']}", headers=loopback_auth_headers()).json()
            return next(item for item in state["tracks"] if item["id"] == track["id"])["notes"]

        ARTIFACTS.mkdir(parents=True, exist_ok=True)
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            context = browser.new_context(viewport={"width": 1400, "height": 900}, locale="en-US")
            page = context.new_page()
            errors = []
            page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
            page.add_init_script("""
                try {
                  window.localStorage.setItem('bdf_studio_ui_locale', 'en-US');
                } catch (e) {}
                window.__bdfStudioOscillators = 0;
                const originalCreate = AudioContext.prototype.createOscillator;
                AudioContext.prototype.createOscillator = function() {
                  window.__bdfStudioOscillators += 1;
                  return originalCreate.call(this);
                };
            """)
            page.goto(base, wait_until="domcontentloaded")
            page.wait_for_selector(f'[data-track-id="{track["id"]}"] .track-name', timeout=10000)
            close_welcome = page.locator('button[aria-label="Close welcome guide"]')
            if close_welcome.count() and close_welcome.first.is_visible():
                close_welcome.first.click()
            page.locator(f'[data-track-id="{track["id"]}"] .track-name').click()
            page.wait_for_selector(".piano-roll-canvas", timeout=5000)
            mover = page.locator('button[title="Note Mover (V); select/move"]')
            brush = page.locator('button[title="Note Brush (B); drag to draw, hold Ctrl/⌘ for off-grid editing"]')
            assert "active" in (mover.get_attribute("class") or "")
            assert "active" not in (brush.get_attribute("class") or "")

            box = page.locator(".piano-roll-canvas").bounding_box()
            assert box
            key_width = 74
            px_per_beat = 112
            cx = box["x"] + key_width + px_per_beat
            cy = box["y"] + 150
            before = page.evaluate("window.__bdfStudioOscillators")
            page.mouse.move(cx, cy)
            page.mouse.down()
            page.mouse.up()
            page.mouse.down()
            page.mouse.up()
            page.wait_for_timeout(650)
            notes = state_notes()
            assert len(notes) == 1
            assert (notes[0]["start_ticks"], notes[0]["duration_ticks"], notes[0]["pitch"], notes[0]["velocity"]) == (480, 60, 71, 90)
            assert page.locator(".lyric-editor").count() == 1
            assert page.evaluate("window.__bdfStudioOscillators") == before + 1
            page.keyboard.press("Escape")
            page.wait_for_timeout(100)

            cx2 = box["x"] + key_width + px_per_beat * 2
            cy2 = box["y"] + 120
            page.mouse.move(cx2, cy2)
            page.mouse.down()
            page.mouse.up()
            page.mouse.down()
            page.mouse.move(cx2 + px_per_beat / 2, cy2, steps=5)
            page.mouse.up()
            page.wait_for_timeout(700)
            notes = state_notes()
            assert len(notes) == 2
            dragged = next(note for note in notes if note["start_ticks"] == 960)
            assert (dragged["duration_ticks"], dragged["pitch"], dragged["velocity"]) == (240, 73, 90)
            page.keyboard.press("Escape")
            page.wait_for_timeout(100)

            # Empty -> existing note -> empty must not reuse stale empty-click state.
            empty_x = box["x"] + key_width + px_per_beat * 4
            page.mouse.click(empty_x, cy)
            page.mouse.click(cx, cy)
            page.wait_for_timeout(100)
            page.mouse.click(empty_x, cy)
            page.wait_for_timeout(500)
            assert len(state_notes()) == 2

            # B still enters the brush workflow and drag creation keeps the previous full-cell initial length.
            page.keyboard.press("b")
            page.wait_for_timeout(80)
            bx = box["x"] + key_width + px_per_beat * 5
            page.mouse.move(bx, cy)
            page.mouse.down()
            page.mouse.move(bx + 20, cy, steps=2)
            page.mouse.up()
            page.wait_for_timeout(650)
            notes = state_notes()
            brush_note = next(note for note in notes if note["start_ticks"] == 2400)
            assert brush_note["duration_ticks"] >= 120
            page.keyboard.press("Escape")
            page.keyboard.press("v")
            assert "active" in (mover.get_attribute("class") or "")

            page.screenshot(path=str(ARTIFACTS / "01_vocal_mover_creation.png"), full_page=True)
            (ARTIFACTS / "results.json").write_text(
                json.dumps(
                    {
                        "plain_double_click": notes[0],
                        "dragged_double_click": dragged,
                        "brush_regression": brush_note,
                        "console_errors": errors,
                    },
                    indent=2,
                )
            )
            assert not errors
            browser.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=3)
        except subprocess.TimeoutExpired:
            server.kill()
