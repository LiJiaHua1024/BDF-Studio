import os
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from tests.browser_utils import default_browser_executable, loopback_auth_headers

ROOT = Path(__file__).resolve().parent.parent
ARTIFACTS = ROOT / "artifacts/e2e_screenshots/general_midi_note_mover_qa"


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
def test_general_midi_note_mover_creation_and_key_audition(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(tmp_path / "data")
    env["BDF_STUDIO_PORT"] = "8852"
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = "http://127.0.0.1:8852"
    try:
        wait_health(base)
        project = httpx.post(f"{base}/api/projects", json={"title": "General MIDI Note Mover QA"}, headers=loopback_auth_headers()).json()
        vocal_track = next(item for item in project["tracks"] if item["type"] == "vocal")
        track = httpx.post(f"{base}/api/projects/{project['id']}/midi-tracks", json={"name": "Keys"}, headers=loopback_auth_headers()).json()["track"]
        httpx.post(
            f"{base}/api/projects/{project['id']}/midi-clips",
            json={"track_id": track["id"], "start_ticks": 0, "duration_ticks": 1920, "name": "Theme"}, headers=loopback_auth_headers()
        ).json()["clip"]

        def state_notes():
            state = httpx.get(f"{base}/api/projects/{project['id']}", headers=loopback_auth_headers()).json()
            midi_track = next(item for item in state["tracks"] if item["id"] == track["id"])
            return midi_track["midi_clips"][0]["notes"]

        ARTIFACTS.mkdir(parents=True, exist_ok=True)
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            page = browser.new_page(viewport={"width": 1400, "height": 900})
            errors = []
            page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
            page.add_init_script("""
                window.__bdfStudioOscillators = 0;
                const originalCreate = AudioContext.prototype.createOscillator;
                AudioContext.prototype.createOscillator = function() {
                  window.__bdfStudioOscillators += 1;
                  return originalCreate.call(this);
                };
            """)
            page.goto(base, wait_until="networkidle")
            page.locator(f'[data-track-id="{track["id"]}"] .track-name').click()
            page.wait_for_selector(".general-midi-editor", timeout=5000)

            mover = page.get_by_role("button", name="Mover", exact=True)
            brush = page.get_by_role("button", name="Brush", exact=True)
            assert "active" in (mover.get_attribute("class") or "")
            assert "active" not in (brush.get_attribute("class") or "")

            wrap_box = page.locator(".general-midi-canvas-wrap").bounding_box()
            speaker_box = page.get_by_role("button", name="Toggle note audition preview", exact=True).bounding_box()
            assert wrap_box and speaker_box
            assert 0 <= speaker_box["x"] - wrap_box["x"] <= 8
            assert 0 <= speaker_box["y"] - wrap_box["y"] <= 4
            assert speaker_box["x"] + speaker_box["width"] <= wrap_box["x"] + 58

            editor = page.locator(".general-midi-canvas-wrap canvas")
            ebox = editor.bounding_box()
            assert ebox
            key_x = ebox["x"] + 16
            key_y = ebox["y"] + 92
            assert page.evaluate("window.__bdfStudioOscillators") == 0
            page.mouse.click(key_x, key_y)
            page.wait_for_timeout(200)
            after_key = page.evaluate("window.__bdfStudioOscillators")
            assert after_key == 1

            speaker = page.get_by_role("button", name="Toggle note audition preview", exact=True)
            speaker.click()
            page.wait_for_timeout(100)
            page.mouse.click(key_x, key_y + 24)
            page.wait_for_timeout(200)
            assert page.evaluate("window.__bdfStudioOscillators") == after_key
            speaker.click()
            page.wait_for_timeout(100)
            page.mouse.click(key_x, key_y + 24)
            page.wait_for_timeout(200)
            assert page.evaluate("window.__bdfStudioOscillators") == after_key + 1

            key_width = 58
            px_per_beat = 112
            cx = ebox["x"] + key_width + px_per_beat
            cy = ebox["y"] + 112
            page.mouse.move(cx, cy)
            page.mouse.down()
            page.mouse.up()
            page.mouse.down()
            page.mouse.up()
            page.wait_for_timeout(550)
            notes = state_notes()
            assert len(notes) == 1
            assert notes[0]["start_ticks"] == 480
            assert notes[0]["duration_ticks"] == 60
            assert notes[0]["velocity"] == 96

            cx2 = ebox["x"] + key_width + px_per_beat * 2
            cy2 = ebox["y"] + 148
            page.mouse.move(cx2, cy2)
            page.mouse.down()
            page.mouse.up()
            page.mouse.down()
            page.mouse.move(cx2 + px_per_beat / 2, cy2, steps=5)
            page.mouse.up()
            page.wait_for_timeout(650)
            notes = state_notes()
            assert len(notes) == 2
            dragged = next(note for note in notes if note["start_ticks"] == 960)
            assert dragged["duration_ticks"] == 240
            assert len({note["pitch"] for note in notes}) == 2

            page.screenshot(path=str(ARTIFACTS / "01_mover_creation_and_key_audition.png"), full_page=True)

            page.locator(f'[data-track-id="{vocal_track["id"]}"] .track-name').click()
            page.wait_for_selector(".piano-roll-wrap canvas", timeout=5000)
            vocal_wrap_box = page.locator(".piano-roll-wrap").bounding_box()
            vocal_speaker_box = page.locator(".piano-roll-wrap").get_by_role("button", name="Toggle note audition preview", exact=True).bounding_box()
            assert vocal_wrap_box and vocal_speaker_box
            assert 0 <= vocal_speaker_box["x"] - vocal_wrap_box["x"] <= 8
            assert 0 <= vocal_speaker_box["y"] - vocal_wrap_box["y"] <= 4
            assert vocal_speaker_box["x"] + vocal_speaker_box["width"] <= vocal_wrap_box["x"] + 64
            vocal_canvas_box = page.locator(".piano-roll-canvas").bounding_box()
            assert vocal_canvas_box
            before_vocal_key = page.evaluate("window.__bdfStudioOscillators")
            page.mouse.click(vocal_canvas_box["x"] + 16, vocal_canvas_box["y"] + 100)
            page.wait_for_timeout(250)
            assert page.evaluate("window.__bdfStudioOscillators") == before_vocal_key + 1
            page.screenshot(path=str(ARTIFACTS / "02_vocal_key_audition.png"), full_page=True)

            (ARTIFACTS / "results.json").write_text(__import__("json").dumps({
                "default_tool": "mover",
                "speaker_offset": [speaker_box["x"] - wrap_box["x"], speaker_box["y"] - wrap_box["y"]],
                "keyboard_audition oscillators": after_key,
                "plain_double_click_note": notes[0],
                "dragged_double_click_note": dragged,
                "console_errors": errors,
            }, indent=2))
            assert not errors
            browser.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=3)
        except subprocess.TimeoutExpired:
            server.kill()
