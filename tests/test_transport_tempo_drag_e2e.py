import os
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from tests.browser_utils import default_browser_executable, loopback_auth_headers

ROOT = Path(__file__).resolve().parent.parent
ARTIFACTS = ROOT / "artifacts/e2e_screenshots/tempo_drag_qa"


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
def test_transport_tempo_vertical_drag_and_exact_entry(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(tmp_path / "data")
    env["BDF_STUDIO_PORT"] = "8799"
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = "http://127.0.0.1:8799"
    try:
        wait_health(base)
        project = httpx.post(f"{base}/api/projects", json={"title": "Tempo Drag QA"}, headers=loopback_auth_headers()).json()
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            page = browser.new_page(viewport={"width": 1400, "height": 900})
            errors = []
            page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
            page.goto(base, wait_until="networkidle")
            page.wait_for_selector(".tempo-box input")
            tempo = page.locator(".tempo-box input")

            def tempo_center():
                box = tempo.bounding_box()
                assert box
                return box["x"] + box["width"] / 2, box["y"] + box["height"] / 2

            cx, cy = tempo_center()

            def wait_bpm(expected: float, timeout: float = 4.0):
                deadline = time.time() + timeout
                while time.time() < deadline:
                    value = httpx.get(f"{base}/api/projects/{project['id']}", headers=loopback_auth_headers()).json()["bpm"]
                    if value == expected:
                        return
                    time.sleep(0.12)
                assert httpx.get(f"{base}/api/projects/{project['id']}", headers=loopback_auth_headers()).json()["bpm"] == expected

            # ACE-style vertical drag: upward raises tempo, downward lowers it. 0.25 BPM/pixel gives exact deterministic control.
            page.mouse.move(cx, cy)
            page.mouse.down()
            page.mouse.move(cx, cy - 40, steps=5)
            page.mouse.up()
            wait_bpm(130)
            cx, cy = tempo_center()
            page.mouse.move(cx, cy)
            page.mouse.down()
            page.mouse.move(cx, cy + 80, steps=5)
            page.mouse.up()
            wait_bpm(110)

            # One undo reverts each continuous drag gesture rather than dozens of intermediate samples.
            page.wait_for_timeout(950)
            cx, cy = tempo_center()
            page.mouse.move(cx, cy)
            page.mouse.down()
            page.mouse.move(cx, cy - 20, steps=4)
            page.mouse.up()
            wait_bpm(115)
            page.keyboard.press("Control+z")
            wait_bpm(110)

            # Double-click remains the exact numeric-entry path.
            tempo.dblclick()
            tempo.fill("127.5")
            wait_bpm(127.5)
            ARTIFACTS.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(ARTIFACTS / "01_tempo_drag.png"))
            assert errors == []
            browser.close()
    finally:
        server.kill()
        server.wait(timeout=5)
