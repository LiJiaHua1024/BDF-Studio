import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from bdf_studio.core.project_store import ProjectStore
from bdf_studio.core.speech_storyboard import save_speech_storyboard_rows
from tests.browser_utils import default_browser_executable, loopback_auth_headers, open_studio_tab

ROOT = Path(__file__).resolve().parent.parent


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _wait_health(base: str) -> None:
    deadline = time.time() + 12
    while time.time() < deadline:
        try:
            if httpx.get(f"{base}/api/health", timeout=0.5, headers=loopback_auth_headers()).status_code == 200:
                return
        except Exception:
            pass
        time.sleep(0.12)
    raise RuntimeError("server did not start")


def _wait_for(predicate, timeout=8, interval=0.15, message="condition timed out"):
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            if predicate():
                return
        except Exception:
            pass
        time.sleep(interval)
    raise AssertionError(message)


def open_speech_section(page):
    """The storyboard sits in the AI workshop's collapsed Speech & Narration accordion."""
    open_studio_tab(page, "ai")
    page.locator(".ai-accordion-head", has_text="Speech & Narration").click()


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_deleting_all_speech_storyboard_rows_survives_reload(tmp_path):
    pytest.importorskip("playwright.sync_api")
    from playwright.sync_api import sync_playwright

    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    data = tmp_path / "data"
    store = ProjectStore(data / "projects")
    project = store.create("Speech storyboard clear")
    rows = [
        {"voice": "en_US-lessac-medium", "text": "first row", "speed": 1.0, "pitch": 0.0, "pause_after_ms": 160.0},
        {"voice": "zh_CN-huayan-medium", "text": "第二行", "speed": 1.0, "pitch": 0.0, "pause_after_ms": 160.0},
    ]
    save_speech_storyboard_rows(data, project.id, rows)

    port = _free_port()
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(data)
    env["BDF_STUDIO_PORT"] = str(port)
    env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = f"http://127.0.0.1:{port}"
    try:
        _wait_health(base)
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            try:
                page = browser.new_page(viewport={"width": 1320, "height": 900})
                errors = []
                page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
                page.goto(base + "/?qa=speech-storyboard-clear", wait_until="networkidle")
                page.wait_for_timeout(700)
                open_speech_section(page)
                def row_count():
                    return page.locator('[data-testid^="speech-row-"]').count()
                _wait_for(lambda: row_count() == 2, message="seeded storyboard rows never rendered")
                page.locator('[data-testid="speech-row-0"] .speech-row-delete').click()
                _wait_for(lambda: row_count() == 1, message="first visible row deletion did not render")
                page.locator('[data-testid="speech-row-0"] .speech-row-delete').click()
                _wait_for(lambda: row_count() == 0, message="final visible row deletion did not render")
                page.wait_for_timeout(1000)

                page.goto(base + "/?qa=speech-storyboard-clear-reload", wait_until="networkidle")
                page.wait_for_timeout(700)
                open_speech_section(page)
                page.wait_for_selector('[data-testid="speech-storyboard"]', timeout=8000)
                _wait_for(lambda: row_count() == 0, timeout=4, message="deleted storyboard rows resurrected after reload")
                assert httpx.get(f"{base}/api/projects/{project.id}/speech/storyboard", timeout=5, headers=loopback_auth_headers()).json()["rows"] == []
                assert errors == [], "browser console errors: " + repr(errors)
            finally:
                browser.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=5)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait(timeout=5)
