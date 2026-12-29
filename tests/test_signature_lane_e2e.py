import os
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from tests.browser_utils import (
    click_tempo_signature_toggle,
    default_browser_executable,
    loopback_auth_headers,
    show_global_lanes,
)

ROOT = Path(__file__).resolve().parent.parent
ARTIFACTS = ROOT / "artifacts/e2e_screenshots/signature_lane_qa"


def wait_health(base: str):
    deadline = time.time() + 10
    while time.time() < deadline:
        try:
            if httpx.get(f"{base}/api/health", timeout=0.5, headers=loopback_auth_headers()).status_code == 200:
                return
        except Exception:
            time.sleep(0.1)
    raise RuntimeError("server did not start")


def saved_project(base: str, project_id: str):
    return httpx.get(f"{base}/api/projects/{project_id}", headers=loopback_auth_headers()).json()


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_signature_lane_measure_markers_editing_drag_clipboard_and_toggle(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(tmp_path / "data")
    env["BDF_STUDIO_PORT"] = "8801"
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = "http://127.0.0.1:8801"
    try:
        wait_health(base)
        project = httpx.post(f"{base}/api/projects", json={"title": "Signature Lane QA"}, headers=loopback_auth_headers()).json()
        seeded = saved_project(base, project["id"])
        seeded["tempo_map"] = [{"ticks": 1920, "bpm": 90, "curve": "step"}]
        httpx.put(f"{base}/api/projects/{project['id']}", json=seeded, headers=loopback_auth_headers()).raise_for_status()
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            page = browser.new_page(viewport={"width": 1400, "height": 900})
            show_global_lanes(page)
            errors = []
            page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
            page.goto(base, wait_until="networkidle")
            page.wait_for_selector(".signature-lane canvas")
            assert page.locator('input[aria-label="Time signature"]').input_value() == "4/4"
            assert page.locator('.tempo-box input').input_value() == "120"
            lane = page.locator(".signature-lane canvas")
            box = lane.bounding_box()
            assert box
            x0, y0 = box["x"] + 196 - 64, box["y"]

            # Hovering the start of measure 2 reveals +; clicking copies the preceding 4/4 value.
            page.mouse.move(x0 + 525, y0 + 23)
            page.wait_for_timeout(100)
            page.mouse.click(x0 + 525, y0 + 23)
            page.wait_for_timeout(650)
            assert saved_project(base, project["id"])["signature_map"] == [{"bar": 1, "numerator": 4, "denominator": 4}]

            # Double-click edits numerator and denominator separately; Enter confirms.
            page.mouse.dblclick(x0 + 525, y0 + 24)
            page.wait_for_selector('input[aria-label="Signature numerator"]')
            page.locator('input[aria-label="Signature numerator"]').fill("3")
            page.locator('input[aria-label="Signature denominator"]').fill("4")
            page.locator('input[aria-label="Signature denominator"]').press("Enter")
            page.wait_for_timeout(650)
            assert saved_project(base, project["id"])["signature_map"] == [{"bar": 1, "numerator": 3, "denominator": 4}]

            # The transport readout uses the variable measure map: tick ~2297 is measure 2, beat 1, subdivision 4 in 3/4.
            arrangement = page.locator(".arrangement-view canvas").bounding_box()
            assert arrangement
            page.mouse.click(arrangement["x"] + 536, arrangement["y"] + 10)
            page.wait_for_timeout(180)
            assert page.locator(".position-readout strong").inner_text() == "2.1.4"
            assert page.locator('input[aria-label="Time signature"]').input_value() == "3/4"
            assert page.locator('.tempo-box input').input_value() == "90"

            # Transport double-click exact entry edits the signature section at the playhead, including arbitrary power-of-two meters.
            transport_signature = page.locator('input[aria-label="Time signature"]')
            transport_signature.dblclick()
            transport_signature.fill("5/8")
            transport_signature.press("Enter")
            page.wait_for_timeout(650)
            assert saved_project(base, project["id"])["signature_map"] == [{"bar": 1, "numerator": 5, "denominator": 8}]
            transport_signature.dblclick()
            transport_signature.fill("3/4")
            transport_signature.press("Enter")
            page.wait_for_timeout(650)
            assert saved_project(base, project["id"])["signature_map"] == [{"bar": 1, "numerator": 3, "denominator": 4}]

            # Zoom the shared timeline out to make three measures visible; horizontal lane zoom remains synchronized.
            lane.hover(position={"x": 66, "y": 24})
            page.keyboard.down("Control")
            for _ in range(8):
                page.mouse.wheel(0, 240)
                page.wait_for_timeout(25)
            page.keyboard.up("Control")
            page.wait_for_timeout(200)

            # Drag the positive marker from measure 2 to measure 3; undo restores its measure-addressed position.
            page.mouse.move(x0 + 280, y0 + 25)
            page.mouse.down()
            page.mouse.move(x0 + 415, y0 + 25, steps=6)
            page.mouse.up()
            page.wait_for_timeout(650)
            assert saved_project(base, project["id"])["signature_map"] == [{"bar": 2, "numerator": 3, "denominator": 4}]
            page.keyboard.press("Control+z")
            page.wait_for_timeout(650)
            assert saved_project(base, project["id"])["signature_map"] == [{"bar": 1, "numerator": 3, "denominator": 4}]
            page.keyboard.press("Control+y")
            page.wait_for_timeout(650)
            assert saved_project(base, project["id"])["signature_map"] == [{"bar": 2, "numerator": 3, "denominator": 4}]

            # Copy the selected marker, paste it at the playhead measure, then delete the pasted marker.
            # The dragged marker remains selected through undo/redo, so no pixel-perfect reselection is needed.
            page.keyboard.press("Control+c")
            # Scroll a little right and paste at the visible playhead measure; exact measure follows the shared timeline.
            lane.hover(position={"x": 300, "y": 24})
            page.mouse.wheel(0, 500)
            page.wait_for_timeout(100)
            arrangement = page.locator(".arrangement-view canvas").bounding_box()
            assert arrangement
            page.mouse.click(arrangement["x"] + 536, arrangement["y"] + 10)
            page.wait_for_timeout(120)
            page.keyboard.press("Control+v")
            page.wait_for_timeout(650)
            pasted_points = saved_project(base, project["id"])["signature_map"]
            assert len(pasted_points) == 2
            assert pasted_points[0] == {"bar": 2, "numerator": 3, "denominator": 4}
            assert pasted_points[1]["bar"] > 2
            assert pasted_points[1]["numerator"] == 3 and pasted_points[1]["denominator"] == 4
            page.keyboard.press("Delete")
            page.wait_for_timeout(650)
            assert saved_project(base, project["id"])["signature_map"] == [{"bar": 2, "numerator": 3, "denominator": 4}]

            # The initial marker value is editable but the marker itself cannot be dragged or deleted.
            page.mouse.move(x0 + 85, y0 + 25)
            page.mouse.down()
            page.mouse.move(x0 + 300, y0 + 25, steps=5)
            page.mouse.up()
            page.wait_for_timeout(450)
            assert all(point["bar"] != 0 for point in saved_project(base, project["id"])["signature_map"])
            assert saved_project(base, project["id"])["time_signature"] == {"numerator": 4, "denominator": 4}

            # BPM/SIG hides and restores both global tracks.
            click_tempo_signature_toggle(page)
            page.wait_for_timeout(150)
            assert page.locator(".signature-lane").count() == 0
            assert page.locator(".tempo-lane").count() == 0
            click_tempo_signature_toggle(page)
            page.wait_for_timeout(150)
            assert page.locator(".signature-lane").count() == 1
            assert page.locator(".tempo-lane").count() == 1

            ARTIFACTS.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(ARTIFACTS / "01_signature_lane.png"))
            assert errors == []
            browser.close()
    finally:
        server.kill()
        server.wait(timeout=5)
