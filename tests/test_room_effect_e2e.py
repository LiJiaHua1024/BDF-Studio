import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import numpy as np
import pytest

from bdf_studio.core.audio import write_wav
from tests.browser_utils import default_browser_executable, loopback_auth_headers

ROOT = Path(__file__).resolve().parent.parent
ARTIFACTS = ROOT / "artifacts/e2e_screenshots/room_effect_qa"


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
def test_room_effect_marker_drag_room_size_and_persistence(tmp_path):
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
        project = httpx.post(f"{base}/api/projects", json={"title": "Room QA"}, headers=loopback_auth_headers()).json()
        project_id = project["id"]
        track_id = project["tracks"][0]["id"]
        second = httpx.post(f"{base}/api/projects/{project_id}/tracks", json={"name": "Harmony", "type": "vocal", "language": "zh", "color": "#ff7a90"}, headers=loopback_auth_headers()).json()
        httpx.patch(f"{base}/api/projects/{project_id}/tracks/{second['id']}", json={"room_x": 0.5, "room_distance": 0.2}, headers=loopback_auth_headers()).raise_for_status()
        renders = tmp_path / "data" / "renders"
        renders.mkdir(parents=True, exist_ok=True)
        fixture_wav = renders / "room_vocal_fixture.wav"
        t = np.arange(48000, dtype=np.float32) / 48000
        fixture = (0.18 * np.sin(2 * np.pi * 220 * t)).astype(np.float32)[:, None]
        write_wav(fixture_wav, fixture, 48000, normalize=False)
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            page = browser.new_page(viewport={"width": 1400, "height": 900})
            console_errors = []
            failed_responses = []
            page.on("console", lambda message: console_errors.append(message.text) if message.type == "error" else None)
            page.on("response", lambda response: failed_responses.append(f"{response.status} {response.url}") if response.status >= 400 else None)
            page.goto(base + "?roomqa=1&bdf_studio_playback_diagnostics=1", wait_until="networkidle")
            page.wait_for_selector(".track-card")
            if page.locator(".mixer-panel").count() == 0:
                page.locator(".mixer-toggle").click()
            page.wait_for_selector(".mixer-panel")
            page.locator(".room-toggle").click()
            page.wait_for_selector(".room-effect-panel")
            assert page.locator(".room-voice-marker").count() == 2
            assert "StudioRoom" in page.get_by_label("Room size").inner_text()
            assert "ChoirHall" in page.get_by_label("Room size").inner_text()
            assert "Church" in page.get_by_label("Room size").inner_text()
            assert "8m×8m" in page.locator(".room-dim-badge").inner_text()
            marker = page.locator(f'.room-voice-marker[data-track-id="{track_id}"]')
            assert marker.get_attribute("data-room-x") == "0"
            assert marker.get_attribute("data-room-distance") == "0"
            page.screenshot(path=str(ARTIFACTS / "01_room_initial.png"))

            space = page.locator(".room-space").bounding_box()
            start = marker.bounding_box()
            assert space and start
            target_x = space["x"] + space["width"] * 0.20
            target_y = space["y"] + space["height"] * 0.205
            page.mouse.move(start["x"] + start["width"] / 2, start["y"] + start["height"] / 2)
            page.mouse.down()
            for step in range(1, 9):
                page.mouse.move(start["x"] + start["width"] / 2 + (target_x - (start["x"] + start["width"] / 2)) * step / 8, start["y"] + start["height"] / 2 + (target_y - (start["y"] + start["height"] / 2)) * step / 8)
                page.wait_for_timeout(20)
            page.mouse.up()
            page.wait_for_timeout(800)
            x = float(marker.get_attribute("data-room-x") or 0)
            distance = float(marker.get_attribute("data-room-distance") or 0)
            assert abs(x - (-0.6)) < 0.04
            assert abs(distance - 0.75) < 0.04
            saved = httpx.get(f"{base}/api/projects/{project_id}", headers=loopback_auth_headers()).json()
            saved_track = next(track for track in saved["tracks"] if track["id"] == track_id)
            assert abs(saved_track["room_x"] - x) < 0.002
            assert abs(saved_track["room_distance"] - distance) < 0.002
            other = next(track for track in saved["tracks"] if track["id"] == second["id"])
            assert other["room_x"] == pytest.approx(0.5, abs=0.001) and other["room_distance"] == pytest.approx(0.2, abs=0.001)
            page.screenshot(path=str(ARTIFACTS / "02_room_dragged.png"))

            # Continuous marker dragging coalesces into one useful undo/redo transaction.
            page.locator('[data-testid="undo-button"]').click()
            page.wait_for_timeout(600)
            assert float(marker.get_attribute("data-room-x") or 9) == 0
            assert float(marker.get_attribute("data-room-distance") or 9) == 0
            page.locator('[data-testid="redo-button"]').click()
            page.wait_for_timeout(600)
            assert abs(float(marker.get_attribute("data-room-x") or 0) - x) < 0.002

            page.get_by_label("Room size").select_option(value="church_30")
            page.wait_for_timeout(800)
            assert httpx.get(f"{base}/api/projects/{project_id}", headers=loopback_auth_headers()).json()["room_size"] == "church_30"

            # Keyboard control is precise and independent per voice.
            harmony = page.locator(f'.room-voice-marker[data-track-id="{second["id"]}"]')
            harmony.focus()
            page.keyboard.press("ArrowRight")
            page.keyboard.press("ArrowUp")
            page.wait_for_timeout(700)
            saved = httpx.get(f"{base}/api/projects/{project_id}", headers=loopback_auth_headers()).json()
            harmony_saved = next(track for track in saved["tracks"] if track["id"] == second["id"])
            lead_saved = next(track for track in saved["tracks"] if track["id"] == track_id)
            assert harmony_saved["room_x"] == pytest.approx(0.53, abs=0.001)
            assert harmony_saved["room_distance"] == pytest.approx(0.23, abs=0.001)
            assert lead_saved["room_x"] == pytest.approx(x, abs=0.002)

            page.reload(wait_until="networkidle")
            if page.locator(".mixer-panel").count() == 0:
                page.locator(".mixer-toggle").click()
            page.wait_for_selector(".mixer-panel")
            page.locator(".room-toggle").click()
            page.wait_for_selector(".room-effect-panel")
            marker = page.locator(f'.room-voice-marker[data-track-id="{track_id}"]')
            assert abs(float(marker.get_attribute("data-room-x") or 0) - x) < 0.002
            assert page.get_by_label("Room size").input_value() == "church_30"

            page.set_viewport_size({"width": 980, "height": 760})
            page.wait_for_timeout(250)
            overflow = page.evaluate("""() => {
              const panel = document.querySelector('.mixer-panel')
              const room = document.querySelector('.room-effect-panel')
              return { panel: [panel.clientWidth, panel.scrollWidth], room: [room.clientWidth, room.scrollWidth] }
            }""")
            assert overflow["panel"][0] == overflow["panel"][1]
            assert overflow["room"][0] == overflow["room"][1]
            page.screenshot(path=str(ARTIFACTS / "03_room_narrow.png"))

            # Browser playback smoke: a real PCM rendered-vocal fixture flows through the
            # nonzero room-position WebAudio chain and the diagnostics-only node registry
            # reflects the exact wet delay/gain/distance/pan values.
            current = httpx.get(f"{base}/api/projects/{project_id}", headers=loopback_auth_headers()).json()
            current["tracks"][0]["clips"] = [{"path": str(fixture_wav), "start_ticks": 0, "duration_ticks": 480, "label": "room vocal fixture"}]
            put = httpx.put(f"{base}/api/projects/{project_id}", json=current, headers=loopback_auth_headers())
            assert put.status_code == 200, put.text[:300]
            page.reload(wait_until="networkidle")
            page.wait_for_selector(".track-card")
            page.locator(".play-button").click()
            page.wait_for_selector(".play-button.playing", timeout=5000)
            page.wait_for_timeout(700)
            diagnostics = page.evaluate("window.__bdfStudioRoomPlaybackDiagnostics || {}")
            lead_diag = diagnostics.get(track_id)
            assert lead_diag, diagnostics
            assert lead_diag["returnsSpatialPanner"] is True
            assert lead_diag["nodeTypes"] == ["GainNode", "DelayNode", "ConvolverNode", "GainNode", "GainNode", "GainNode", "StereoPannerNode"]
            expected_delay = distance * 30.0 / 343.0
            assert lead_diag["wetDelaySeconds"] == pytest.approx(expected_delay, abs=0.002)
            assert lead_diag["wetGain"] == pytest.approx(0.30 * distance, abs=0.002)
            assert lead_diag["distanceGain"] == pytest.approx(10 ** ((-8.0 * distance) / 20.0), rel=0.002)
            assert lead_diag["spatialPan"] == pytest.approx(x * (1 - 0.35 * distance), abs=0.002)
            page.locator(".play-button.playing").click()
            page.wait_for_timeout(250)
            page.screenshot(path=str(ARTIFACTS / "04_room_playback_diagnostics.png"))
            (ARTIFACTS / "playback_diagnostics.json").write_text(json.dumps(lead_diag, indent=2), encoding="utf-8")

            assert console_errors == []
            assert failed_responses == []
            (ARTIFACTS / "results.json").write_text(json.dumps({
                "passed": True,
                "project_id": project_id,
                "dragged_x": x,
                "dragged_distance": distance,
                "room_size": "church_30",
                "playback_diagnostics": lead_diag,
                "console_errors": console_errors,
                "failed_responses": failed_responses,
            }, indent=2), encoding="utf-8")
            browser.close()
    finally:
        server.kill()
        server.wait(timeout=5)
