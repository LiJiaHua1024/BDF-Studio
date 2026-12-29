import json
import os
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from tests.browser_utils import (
    default_browser_executable,
    loopback_auth_headers,
    open_midi_clip_actions,
)

ROOT = Path(__file__).resolve().parent.parent
PPQ = 480
PX_PER_BEAT = 112
KEY_WIDTH = 74


def wait_health(base: str):
    deadline = time.time() + 10
    while time.time() < deadline:
        try:
            if httpx.get(f"{base}/api/health", timeout=0.5, headers=loopback_auth_headers()).status_code == 200:
                return
        except Exception:
            time.sleep(0.1)
    raise RuntimeError("server did not start")


def wait_for(predicate, timeout=5, message="condition did not become true"):
    deadline = time.time() + timeout
    while time.time() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.12)
    raise AssertionError(message)


def controller_payload_when_ready(page, timeout=4):
    deadline = time.time() + timeout
    text = ""
    while time.time() < deadline:
        try:
            text = page.evaluate("() => navigator.clipboard.readText()")
            if "bdf-studio-general-midi-clipboard" in text:
                payload = json.loads(text)
                controller = payload.get("controller")
                if payload.get("focus") == "controller" and controller:
                    return payload
        except Exception:
            pass
        time.sleep(0.1)
    raise AssertionError(f"expected multi-lane controller clipboard payload: {text[:160]}")


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_general_midi_multilane_controller_marquee_clipboard_move_delete_and_layout_browser(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(tmp_path / "data")
    env["BDF_STUDIO_PORT"] = "8850"
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = "http://127.0.0.1:8850"
    try:
        wait_health(base)
        project = httpx.post(f"{base}/api/projects", json={"title": "GM multi-lane controller QA"}, headers=loopback_auth_headers()).json()
        track = httpx.post(f"{base}/api/projects/{project['id']}/midi-tracks", json={"name": "Keys"}, headers=loopback_auth_headers()).json()["track"]
        clip = httpx.post(f"{base}/api/projects/{project['id']}/midi-clips", json={"track_id": track["id"], "start_ticks": 0, "duration_ticks": 3840, "name": "Theme"}, headers=loopback_auth_headers()).json()["clip"]
        for key, points in {
            "pitch_bend": [{"tick": 240, "value": -4000}, {"tick": 480, "value": 4000}],
            "cc64": [{"tick": 240, "value": 20}, {"tick": 480, "value": 90}],
        }.items():
            response = httpx.put(f"{base}/api/projects/{project['id']}/midi-clips/{clip['id']}/controllers/{key}", json={"points": points}, headers=loopback_auth_headers())
            assert response.status_code == 200, response.text

        layout = {
            "version": 1,
            "lanes": [
                {"id": "lane_velocity", "key": "velocity", "height": 64},
                {"id": "lane_pitch", "key": "pitch_bend", "height": 92},
                {"id": "lane_cc64", "key": "cc64", "height": 78},
            ],
        }
        project_file = tmp_path / "data" / "projects" / f"{project['id']}.bdfproj"
        stored = json.loads(project_file.read_text())
        stored["metadata"]["gm_controller_lane_layout"] = layout
        project_file.write_text(json.dumps(stored))

        def state_clip():
            state = httpx.get(f"{base}/api/projects/{project['id']}", headers=loopback_auth_headers()).json()
            return state, next(item for item in state["tracks"] if item["id"] == track["id"])["midi_clips"][0]

        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            context = browser.new_context(viewport={"width": 1400, "height": 900}, permissions=["clipboard-read", "clipboard-write"])
            page = context.new_page()
            errors = []
            page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
            page.goto(f"{base}/?qa=gm-multilane-controller", wait_until="networkidle")
            page.wait_for_timeout(650)
            page.locator(f'[data-track-id="{track["id"]}"] .track-name').click()
            page.wait_for_selector(".general-midi-editor", timeout=5000)
            page.get_by_role("button", name="Mover", exact=True).click()
            editor = page.locator(".general-midi-canvas-wrap canvas")
            ebox = editor.bounding_box()
            assert ebox

            # Project-level visibility, order, and height are editable and survive reload.
            initial_pitch_center_y = ebox["y"] + ebox["height"] - 78 - 46
            page.mouse.click(ebox["x"] + 90, initial_pitch_center_y)
            open_midi_clip_actions(page).get_by_role("menuitem", name="Lane up").click()
            page.wait_for_timeout(180)
            open_midi_clip_actions(page).get_by_role("menuitem", name="Lane taller").click()
            page.wait_for_timeout(300)
            reordered_velocity_center_y = ebox["y"] + ebox["height"] - 78 - 32
            page.mouse.click(ebox["x"] + 90, reordered_velocity_center_y)
            open_midi_clip_actions(page).get_by_role("menuitem", name="Remove lane").click()

            def final_layout():
                state, _ = state_clip()
                return state.get("metadata", {}).get("gm_controller_lane_layout", {}).get("lanes")

            wait_for(
                lambda: final_layout() == [
                    {"id": "lane_pitch", "key": "pitch_bend", "height": 105},
                    {"id": "lane_cc64", "key": "cc64", "height": 78},
                ],
                message="project-level controller lane layout was not persisted",
            )
            page.reload(wait_until="networkidle")
            page.wait_for_timeout(700)
            page.locator(f'[data-track-id="{track["id"]}"] .track-name').click()
            page.wait_for_selector(".general-midi-editor", timeout=5000)
            page.get_by_role("button", name="Mover", exact=True).click()
            editor = page.locator(".general-midi-canvas-wrap canvas")
            ebox = editor.bounding_box()
            assert ebox

            height = ebox["height"]
            cc_bounds = {"top": height - 78, "bottom": height}
            pitch_bounds = {"top": height - 183, "bottom": height - 78}

            def editor_x(local_tick):
                return ebox["x"] + KEY_WIDTH + (local_tick / PPQ) * PX_PER_BEAT

            def control_y(value, bounds, low, high):
                inner_top = bounds["top"] + 7
                inner_bottom = bounds["bottom"] - 8
                return ebox["y"] + inner_bottom - ((value - low) / (high - low)) * (inner_bottom - inner_top)

            def cc_y(value):
                return control_y(value, cc_bounds, 0, 127)

            def pitch_y(value):
                return control_y(value, pitch_bounds, -8192, 8191)

            # One marquee crossing both visible controller lanes selects both curves synchronously.
            page.mouse.move(editor_x(240) - 18, ebox["y"] + pitch_bounds["top"] + 2)
            page.mouse.down()
            page.mouse.move(editor_x(480) + 18, ebox["y"] + cc_bounds["bottom"] - 2, steps=8)
            page.mouse.up()
            page.wait_for_timeout(250)
            page.keyboard.press("Control+c")
            payload = controller_payload_when_ready(page)
            controller = payload["controller"]
            assert controller["key"] == "pitch_bend"
            assert controller["spanTicks"] == 240
            assert [layer["key"] for layer in controller["layers"]] == ["pitch_bend", "cc64"]
            assert controller["points"] == [{"tick": 0, "value": -4000}, {"tick": 240, "value": 4000}]
            assert controller["layers"][1]["points"] == [{"tick": 0, "value": 20}, {"tick": 240, "value": 90}]

            # Dragging one member of that cross-lane selection moves both curves by the
            # same bounded time delta rather than collapsing lanes independently.
            page.mouse.move(editor_x(240), pitch_y(-4000))
            page.mouse.down()
            page.mouse.move(editor_x(240) + 56, pitch_y(-4000), steps=5)
            page.mouse.up()

            def moved_ticks():
                _, current = state_clip()
                return {
                    key: sorted(point["tick"] for point in current["controller_curves"][key])
                    for key in ("pitch_bend", "cc64")
                }

            wait_for(lambda: moved_ticks() == {"pitch_bend": [480, 720], "cc64": [480, 720]}, message="cross-lane controller move did not synchronize")
            _, current = state_clip()
            assert sorted(point["value"] for point in current["controller_curves"]["pitch_bend"]) == [-4000, 4000]
            assert sorted(point["value"] for point in current["controller_curves"]["cc64"]) == [20, 90]

            # Copy/paste preserves all copied lanes with fresh IDs and relative timing.
            page.keyboard.press("Control+c")
            controller_payload_when_ready(page)
            page.mouse.click(editor_x(1440), ebox["y"] + 9)
            page.keyboard.press("Control+v")

            def pasted_ticks():
                _, current = state_clip()
                return {
                    key: sorted(point["tick"] for point in current["controller_curves"][key])
                    for key in ("pitch_bend", "cc64")
                }

            expected = {"pitch_bend": [480, 720, 1440, 1680], "cc64": [480, 720, 1440, 1680]}
            wait_for(lambda: pasted_ticks() == expected, message="multi-lane controller paste did not preserve both layers")
            _, current = state_clip()
            for key in ("pitch_bend", "cc64"):
                ids = [point["id"] for point in current["controller_curves"][key]]
                assert len(ids) == len(set(ids))

            # The pasted cross-lane selection is active immediately, so one Delete removes
            # the synchronized pasted anchors while leaving the moved originals intact.
            page.keyboard.press("Delete")
            wait_for(lambda: moved_ticks() == {"pitch_bend": [480, 720], "cc64": [480, 720]}, message="multi-lane controller delete did not synchronize")
            assert not [error for error in errors if "favicon" not in error]
            context.close()
            browser.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=5)
        except subprocess.TimeoutExpired:
            server.kill()
