import os
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from tests.browser_utils import default_browser_executable, loopback_auth_headers

ROOT = Path(__file__).resolve().parent.parent
ARTIFACTS = ROOT / "artifacts/e2e_screenshots/tempo_section_transport_qa"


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
def test_transport_tempo_edits_current_section_and_ace_range(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(tmp_path / "data")
    env["BDF_STUDIO_PORT"] = "8796"
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = "http://127.0.0.1:8796"
    try:
        wait_health(base)
        project = httpx.post(f"{base}/api/projects", json={"title": "Tempo Section QA"}, headers=loopback_auth_headers()).json()
        current = httpx.get(f"{base}/api/projects/{project['id']}", headers=loopback_auth_headers()).json()
        current["tempo_map"] = [{"ticks": 0, "bpm": 120, "curve": "step"}, {"ticks": 1920, "bpm": 150, "curve": "step"}]
        put = httpx.put(f"{base}/api/projects/{project['id']}", json=current, headers=loopback_auth_headers())
        assert put.status_code == 200, put.text[:300]
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            page = browser.new_page(viewport={"width": 1400, "height": 900})
            errors = []
            page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
            page.goto(base, wait_until="networkidle")
            page.wait_for_selector(".arrangement-view canvas")
            canvas = page.locator(".arrangement-view canvas").first
            tempo = page.locator(".tempo-box input")

            # In the first section, the transport edits canonical tick-zero project BPM.
            tempo.fill("1")
            page.wait_for_timeout(800)
            saved = httpx.get(f"{base}/api/projects/{project['id']}", headers=loopback_auth_headers()).json()
            assert saved["bpm"] == 1
            assert next(point for point in saved["tempo_map"] if point["ticks"] == 1920)["bpm"] == 150

            # At/after the positive tempo point, the same control edits only that section.
            canvas.click(position={"x": 512, "y": 10})
            page.wait_for_timeout(180)
            tempo.fill("360")
            page.wait_for_timeout(800)
            saved = httpx.get(f"{base}/api/projects/{project['id']}", headers=loopback_auth_headers()).json()
            assert saved["bpm"] == 1
            assert next(point for point in saved["tempo_map"] if point["ticks"] == 1920)["bpm"] == 360

            # Returning to the first section leaves that later point untouched; out-of-range input clamps to ACE's 1-360 BPM range.
            canvas.click(position={"x": 288, "y": 10})
            page.wait_for_timeout(180)
            tempo.fill("120")
            page.wait_for_timeout(700)
            tempo.fill("999")
            page.wait_for_timeout(800)
            saved = httpx.get(f"{base}/api/projects/{project['id']}", headers=loopback_auth_headers()).json()
            assert saved["bpm"] == 360
            assert next(point for point in saved["tempo_map"] if point["ticks"] == 1920)["bpm"] == 360
            tempo.fill("0")
            page.wait_for_timeout(800)
            assert httpx.get(f"{base}/api/projects/{project['id']}", headers=loopback_auth_headers()).json()["bpm"] == 1
            ARTIFACTS.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(ARTIFACTS / "01_tempo_section_ranges.png"))
            assert errors == []
            browser.close()
    finally:
        server.kill()
        server.wait(timeout=5)
