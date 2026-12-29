import os
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from tests.browser_utils import default_browser_executable, loopback_auth_headers, open_studio_tab

ROOT = Path(__file__).resolve().parent.parent
ARTIFACTS = ROOT / "artifacts" / "e2e_screenshots" / "inspire_me_qa"


def wait_health(base: str, timeout: float = 10.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            if httpx.get(f"{base}/api/health", timeout=0.5, headers=loopback_auth_headers()).status_code == 200:
                return
        except Exception:
            time.sleep(0.1)
    raise RuntimeError("test server did not become healthy")


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_inspire_me_instrumental_and_lyric_guided_generation(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(tmp_path / "data")
    env["BDF_STUDIO_PORT"] = "8867"
    env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = "http://127.0.0.1:8867"
    try:
        wait_health(base)
        project = httpx.post(f"{base}/api/projects", json={"title": "Inspire Me QA"}, headers=loopback_auth_headers()).json()
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            page = browser.new_page(viewport={"width": 1280, "height": 900})
            errors = []
            page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
            page.goto(base + "/?qa=inspire-me", wait_until="networkidle")
            open_studio_tab(page, "ai")
            # Inspire Me now lives in the AI workshop's collapsed "Text to Music" accordion.
            page.locator(".ai-accordion-head", has_text="Text to Music").click()
            page.wait_for_selector(".ai-accordion-card.is-open .instrumental-generate-button", timeout=5000)
            page.locator(".instrumental-duration-input").fill("1")
            page.locator(".instrumental-generate-button").click()
            deadline = time.time() + 20
            labels = []
            while time.time() < deadline:
                state = httpx.get(f"{base}/api/projects/{project['id']}", headers=loopback_auth_headers()).json()
                labels = [clip.get("label") for track in state["tracks"] for clip in track.get("clips", [])]
                if "Generated instrumental" in labels:
                    break
                time.sleep(0.15)
            assert "Generated instrumental" in labels

            page.locator(".inspire-instrumental-input").uncheck()
            page.locator(".inspire-lyrics-input").fill("La la la\nWe sing tonight")
            page.locator(".instrumental-generate-button").click()
            deadline = time.time() + 20
            jobs = []
            while time.time() < deadline:
                state = httpx.get(f"{base}/api/projects/{project['id']}", headers=loopback_auth_headers()).json()
                labels = [clip.get("label") for track in state["tracks"] for clip in track.get("clips", [])]
                jobs = httpx.get(f"{base}/api/jobs", headers=loopback_auth_headers()).json()
                if "Generated song" in labels:
                    break
                time.sleep(0.15)
            assert "Generated song" in labels
            lyric_job = next(job for job in jobs if job.get("lyrics"))
            assert lyric_job["lyrics"] == "La la la\nWe sing tonight"
            assert lyric_job["mode"] == "text2music"
            ARTIFACTS.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(ARTIFACTS / "01_inspire_me_generated.png"), full_page=True)
            overflow = page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth")
            assert overflow <= 1
            assert errors == []
            browser.close()
    finally:
        server.terminate()
        server.wait(timeout=5)
