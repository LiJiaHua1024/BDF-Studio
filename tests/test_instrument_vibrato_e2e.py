import os
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from tests.browser_utils import default_browser_executable, loopback_auth_headers

ROOT = Path(__file__).resolve().parent.parent
ARTIFACTS = ROOT / "artifacts/e2e_screenshots/instrument_expression_qa"


def wait_health(base: str):
    deadline = time.time() + 10
    while time.time() < deadline:
        try:
            if httpx.get(f"{base}/api/health", timeout=0.5, headers=loopback_auth_headers()).status_code == 200:
                return
        except Exception:
            time.sleep(0.1)
    raise RuntimeError("server did not start")


def project_with_ai_clip(base: str):
    project = httpx.post(f"{base}/api/projects", json={"title": "Instrument vibrato QA"}, headers=loopback_auth_headers()).json()
    track = project["tracks"][0]
    track.update({
        "type": "ai_instrument",
        "name": "Solo violin",
        "voice_id": "",
        "language": "",
        "notes": [],
        "vocal_clips": [],
        "instrument_name": "violin",
        "instrument_backend": "midi-ddsp",
        "midi_program": 40,
        "midi_clips": [{
            "id": "midiclip_vibrato",
            "name": "Instrument Clip",
            "start_ticks": 0,
            "duration_ticks": 3840,
            "notes": [{
                "id": "midinote_vibrato",
                "start_ticks": 0,
                "duration_ticks": 480,
                "pitch": 60,
                "velocity": 100,
                "articulation": "smart",
            }],
            "controller_curves": {},
            "disabled": False,
            "color": None,
            "fade_in_ticks": 0,
            "fade_out_ticks": 0,
        }],
    })
    response = httpx.put(f"{base}/api/projects/{project['id']}", json=project, headers=loopback_auth_headers())
    assert response.status_code == 200, response.text
    return project["id"]


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_ai_instrument_vibrato_browser_slice(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(tmp_path / "data")
    env["BDF_STUDIO_PORT"] = "8825"
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = "http://127.0.0.1:8825"
    try:
        wait_health(base)
        project_id = project_with_ai_clip(base)
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            page = browser.new_page(viewport={"width": 1400, "height": 900})
            console_errors = []
            network_failures = []
            page.on("console", lambda message: console_errors.append(message.text) if message.type == "error" else None)
            page.on("requestfailed", lambda request: network_failures.append(request.url))
            page.goto(f"{base}/?task322={int(time.time() * 1000)}", wait_until="networkidle")
            page.wait_for_selector(".general-midi-editor", timeout=5000)
            lane_select = page.locator('select[aria-label="MIDI controller lane"]')
            assert lane_select.locator('option[value="vibrato"]').count() == 1
            assert lane_select.locator('option[value="brightness"]').count() == 1
            assert lane_select.locator('option[value="volume"]').count() == 1
            assert lane_select.locator('option[value="attack"]').count() == 1
            lane_select.select_option("vibrato")
            page.get_by_role("button", name="Brush", exact=True).click()

            canvas = page.locator(".general-midi-canvas-wrap canvas")
            box = canvas.bounding_box()
            assert box
            lane_y = box["y"] + box["height"] - 34
            start_x = box["x"] + 115
            page.mouse.move(start_x, lane_y)
            page.mouse.down()
            page.mouse.move(start_x + 130, lane_y - 18, steps=12)
            page.mouse.up()
            page.wait_for_timeout(550)
            state = httpx.get(f"{base}/api/projects/{project_id}", headers=loopback_auth_headers()).json()
            clip_state = state["tracks"][0]["midi_clips"][0]
            points = clip_state.get("controller_curves", {}).get("vibrato", [])
            assert len(points) >= 2
            assert all(0 <= point["value"] <= 127 for point in points)

            page.reload(wait_until="networkidle")
            page.wait_for_selector(".general-midi-editor", timeout=5000)
            state = httpx.get(f"{base}/api/projects/{project_id}", headers=loopback_auth_headers()).json()
            persisted = state["tracks"][0]["midi_clips"][0].get("controller_curves", {}).get("vibrato", [])
            assert len(persisted) == len(points)

            # ACE documents right-click/drag erase for expression controls. The
            # BDF Studio lane erases anchors in a small horizontal radius along the drag.
            box = canvas.bounding_box()
            assert box
            lane_y = box["y"] + box["height"] - 34
            page.mouse.move(start_x, lane_y)
            page.mouse.down(button="right")
            page.mouse.move(start_x + 130, lane_y, steps=10)
            page.mouse.up(button="right")
            page.wait_for_timeout(550)
            state = httpx.get(f"{base}/api/projects/{project_id}", headers=loopback_auth_headers()).json()
            erased = state["tracks"][0]["midi_clips"][0].get("controller_curves", {}).get("vibrato", [])
            assert len(erased) < len(persisted)

            page.keyboard.press("ControlOrMeta+z")
            page.wait_for_timeout(550)
            state = httpx.get(f"{base}/api/projects/{project_id}", headers=loopback_auth_headers()).json()
            restored = state["tracks"][0]["midi_clips"][0].get("controller_curves", {}).get("vibrato", [])
            assert len(restored) >= len(erased)
            page.keyboard.press("ControlOrMeta+z")
            page.wait_for_timeout(550)
            state = httpx.get(f"{base}/api/projects/{project_id}", headers=loopback_auth_headers()).json()
            undone = state["tracks"][0]["midi_clips"][0].get("controller_curves", {}).get("vibrato", [])
            assert len(undone) <= len(restored)

            lane_select.select_option("brightness")
            page.get_by_role("button", name="Brush", exact=True).click()
            page.wait_for_timeout(150)
            box = canvas.bounding_box()
            assert box
            lane_y = box["y"] + box["height"] - 34
            brightness_x = box["x"] + 130
            page.mouse.move(brightness_x, lane_y)
            page.mouse.down()
            page.mouse.move(brightness_x + 90, lane_y - 22, steps=10)
            page.mouse.up()
            page.wait_for_timeout(550)
            state = httpx.get(f"{base}/api/projects/{project_id}", headers=loopback_auth_headers()).json()
            brightness_points = state["tracks"][0]["midi_clips"][0].get("controller_curves", {}).get("brightness", [])
            assert len(brightness_points) >= 2
            assert all(0 <= point["value"] <= 127 for point in brightness_points)
            page.reload(wait_until="networkidle")
            page.wait_for_selector(".general-midi-editor", timeout=5000)
            state = httpx.get(f"{base}/api/projects/{project_id}", headers=loopback_auth_headers()).json()
            persisted_brightness = state["tracks"][0]["midi_clips"][0].get("controller_curves", {}).get("brightness", [])
            assert len(persisted_brightness) == len(brightness_points)

            lane_select.select_option("volume")
            page.get_by_role("button", name="Brush", exact=True).click()
            page.wait_for_timeout(150)
            box = canvas.bounding_box()
            assert box
            lane_y = box["y"] + box["height"] - 34
            volume_x = box["x"] + 150
            page.mouse.move(volume_x, lane_y)
            page.mouse.down()
            page.mouse.move(volume_x + 95, lane_y - 20, steps=10)
            page.mouse.up()
            page.wait_for_timeout(550)
            state = httpx.get(f"{base}/api/projects/{project_id}", headers=loopback_auth_headers()).json()
            volume_points = state["tracks"][0]["midi_clips"][0].get("controller_curves", {}).get("volume", [])
            assert len(volume_points) >= 2
            assert all(0 <= point["value"] <= 127 for point in volume_points)
            page.reload(wait_until="networkidle")
            page.wait_for_selector(".general-midi-editor", timeout=5000)
            state = httpx.get(f"{base}/api/projects/{project_id}", headers=loopback_auth_headers()).json()
            persisted_volume = state["tracks"][0]["midi_clips"][0].get("controller_curves", {}).get("volume", [])
            assert len(persisted_volume) == len(volume_points)

            expression_lanes = page.locator('select[aria-label="MIDI controller lane"] option').all_text_contents()
            for lane_label in ("Vibrato (Expression)", "Brightness (Expression)", "Volume (Expression)", "Attack (Expression)"):
                assert lane_label in expression_lanes
            ARTIFACTS.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(ARTIFACTS / "01_expression_editor.png"), full_page=True)
            page.set_viewport_size({"width": 900, "height": 700})
            page.wait_for_timeout(350)
            assert lane_select.count() == 1
            page.screenshot(path=str(ARTIFACTS / "02_narrow_layout.png"), full_page=True)
            assert not console_errors, console_errors
            assert not [url for url in network_failures if "/api/events" not in url], network_failures
            browser.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=3)
        except subprocess.TimeoutExpired:
            server.kill()
