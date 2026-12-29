import os
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from tests.browser_utils import default_browser_executable, loopback_auth_headers, show_global_lanes

ROOT = Path(__file__).resolve().parent.parent
ARTIFACTS = ROOT / "artifacts/e2e_screenshots/tempo_lane_interaction_qa"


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
def test_tempo_lane_ace_interactions(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(tmp_path / "data")
    env["BDF_STUDIO_PORT"] = "8802"
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = "http://127.0.0.1:8802"
    try:
        wait_health(base)
        project = httpx.post(f"{base}/api/projects", json={"title": "Tempo Lane QA"}, headers=loopback_auth_headers()).json()
        current = httpx.get(f"{base}/api/projects/{project['id']}", headers=loopback_auth_headers()).json()
        current["tempo_map"] = [
            {"ticks": 0, "bpm": 120, "curve": "step"},
            {"ticks": 960, "bpm": 100, "curve": "step"},
            {"ticks": 1920, "bpm": 140, "curve": "step"},
        ]
        assert httpx.put(f"{base}/api/projects/{project['id']}", json=current, headers=loopback_auth_headers()).status_code == 200

        def saved():
            return httpx.get(f"{base}/api/projects/{project['id']}", headers=loopback_auth_headers()).json()

        def positive():
            return sorted((p for p in saved()["tempo_map"] if p["ticks"] > 0), key=lambda p: p["ticks"])

        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            page = browser.new_page(viewport={"width": 1400, "height": 900})
            show_global_lanes(page)
            errors = []
            page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
            page.goto(base, wait_until="networkidle")
            page.wait_for_selector(".tempo-lane canvas")
            tempo_box = page.locator(".tempo-lane canvas").bounding_box()
            arrangement_box = page.locator(".arrangement-view canvas").first.bounding_box()
            assert tempo_box and arrangement_box
            assert tempo_box["y"] < arrangement_box["y"]

            # Clicking creates ACE's documented linear transition by default at 120 BPM/tick 1440.
            x0 = tempo_box["x"] + 196 - 64  # global lanes draw their own label column, as wide as the track rail
            y0 = tempo_box["y"]
            page.mouse.click(x0 + 400, y0 + 20)
            page.wait_for_timeout(650)
            created = next((point for point in positive() if point["ticks"] == 1440), None)
            assert created and created["curve"] == "linear"
            assert created["bpm"] == pytest.approx(120, abs=.15)

            # Ctrl/Cmd bypasses horizontal snap without crossing neighboring points.
            page.mouse.move(x0 + 400, y0 + 20)
            page.mouse.down()
            page.keyboard.down("Control")
            page.mouse.move(x0 + 390, y0 + 20, steps=4)
            page.mouse.up()
            page.keyboard.up("Control")
            page.wait_for_timeout(650)
            moved = next((point for point in positive() if 1300 < point["ticks"] < 1440), None)
            assert moved and moved["ticks"] % 120 != 0
            moved_tick = moved["ticks"]

            # A large ordinary drag snaps and cannot pass the adjacent positive point at 960.
            mx = x0 + 64 + moved_tick / 480 * 112
            page.mouse.move(mx, y0 + 20)
            page.mouse.down()
            page.mouse.move(mx - 300, y0 + 20, steps=8)
            page.mouse.up()
            page.wait_for_timeout(650)
            constrained = next((point for point in positive() if point["bpm"] == pytest.approx(120, abs=.2)), None)
            assert constrained and constrained["ticks"] == 1080

            # The transition into the constrained linear point exposes a midpoint curve handle; vertical drag stores a curved approximation.
            start_tick = 960
            end_tick = constrained["ticks"]
            handle_tick = (start_tick + end_tick) / 2
            hx = x0 + 64 + handle_tick / 480 * 112
            midpoint_bpm = (100 + constrained["bpm"]) / 2
            hy = y0 + 8 + (180 - midpoint_bpm) / 120 * 24
            page.mouse.move(hx, hy)
            page.mouse.down()
            page.mouse.move(hx, hy - 9, steps=5)
            page.mouse.up()
            curved = {}
            for _ in range(30):
                curved = next(point for point in positive() if point["ticks"] == 1080)
                if curved["curve"] == "linear" and curved.get("curve_mid_bpm") is not None:
                    break
                page.wait_for_timeout(100)
            assert curved["curve"] == "linear"
            assert curved.get("curve_mid_bpm") is not None
            assert curved["curve_mid_bpm"] > curved["bpm"]

            # Double-clicking the handle resets the segment straight; double-clicking the positive point deletes it.
            page.mouse.move(hx, hy - 9)
            page.mouse.dblclick(hx, hy - 9)
            page.wait_for_timeout(650)
            reset = next(point for point in positive() if point["ticks"] == 1080)
            assert reset.get("curve_mid_bpm") in (None, 0)
            delete_x = x0 + 64 + 1080 / 480 * 112
            page.mouse.dblclick(delete_x, y0 + 20)
            page.wait_for_timeout(650)
            assert all(point["ticks"] != 1080 for point in positive())

            # Right-click opens the documented typed-value/delete menu instead of deleting immediately.
            page.mouse.click(x0 + 400, y0 + 20)
            page.wait_for_timeout(550)
            page.mouse.click(x0 + 400, y0 + 20, button="right")
            page.wait_for_selector(".tempo-context-menu")
            page.locator(".tempo-context-menu input").fill("133.5")
            # The typed BPM commits on Enter/blur since 0ef1ae6e, not on every keystroke.
            page.keyboard.press("Enter")
            page.wait_for_timeout(650)
            edited = next(point for point in positive() if point["ticks"] == 1440)
            assert edited["bpm"] == pytest.approx(133.5)
            page.locator(".tempo-context-menu button.danger").click()
            page.wait_for_timeout(650)
            assert all(point["ticks"] != 1440 for point in positive())

            # Tempo Brush writes dense fine-grained linear points, not a fake automation lane.
            page.locator('button[aria-label="Tempo Brush"]').click()
            page.mouse.move(x0 + 250, y0 + 20)
            page.mouse.down()
            page.mouse.move(x0 + 450, y0 + 25, steps=10)
            page.mouse.up()
            page.wait_for_timeout(800)
            brushed = positive()
            assert len(brushed) >= 8
            assert sum(1 for point in brushed if point["curve"] == "linear") >= 6
            page.locator('button[aria-label="Tempo Brush"]').click()

            # Manual display limits persist in project metadata, and Auto restores adaptive 60-180 behavior.
            page.locator('button[aria-label="Tempo display range"]').click()
            page.locator('input[aria-label="Tempo display minimum"]').fill("40")
            page.keyboard.press("Enter")
            page.locator('input[aria-label="Tempo display maximum"]').fill("200")
            page.keyboard.press("Enter")
            page.wait_for_timeout(700)
            metadata = saved()["metadata"]
            assert metadata["tempo_display_min"] == 40
            assert metadata["tempo_display_max"] == 200
            page.locator(".tempo-range-popover button").click()
            page.wait_for_timeout(650)
            metadata = saved()["metadata"]
            assert "tempo_display_min" not in metadata and "tempo_display_max" not in metadata
            page.locator('button[aria-label="Tempo display range"]').click()
            page.wait_for_timeout(120)

            ARTIFACTS.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(ARTIFACTS / "01_tempo_lane_interactions.png"))
            assert errors == []
            browser.close()
    finally:
        server.kill()
        server.wait(timeout=5)
