import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from bdf_studio.core.project_store import ProjectStore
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
def test_speech_storyboard_external_replacement_invalidate_open_panel_without_reload(tmp_path):
    pytest.importorskip("playwright.sync_api")
    from playwright.sync_api import sync_playwright

    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    data = tmp_path / "data"
    store = ProjectStore(data / "projects")
    project = store.create("Speech storyboard sync")
    port = _free_port()
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(data)
    env["BDF_STUDIO_PORT"] = str(port)
    env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = f"http://127.0.0.1:{port}"
    first_rows = [{"voice": "en_US-lessac-medium", "text": "external storyboard row", "speed": 1.25, "pitch": 2.0, "pause_after_ms": 240.0}]
    second_rows = [
        {"voice": "en_US-lessac-medium", "text": "cli replacement row", "speed": 1.0, "pitch": 0.0, "pause_after_ms": 160.0},
        {"voice": "zh_CN-huayan-medium", "text": "第二行", "speed": 0.9, "pitch": -1.0, "pause_after_ms": 80.0},
    ]
    try:
        _wait_health(base)
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            try:
                page = browser.new_page(viewport={"width": 1320, "height": 900})
                errors = []
                page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
                page.goto(base + "/?qa=speech-storyboard-sync", wait_until="networkidle")
                page.wait_for_timeout(700)
                open_speech_section(page)
                page.wait_for_selector('[data-testid="speech-storyboard"]', timeout=8000)
                assert page.locator('[data-testid^="speech-row-"]').count() == 0

                response = httpx.put(f"{base}/api/projects/{project.id}/speech/storyboard", json={"rows": first_rows}, timeout=10, headers=loopback_auth_headers())
                assert response.status_code == 200, response.text
                first_text = page.locator('[data-testid="speech-row-0"] .speech-row-text')
                _wait_for(
                    lambda: first_text.count() == 1 and first_text.input_value() == "external storyboard row",
                    message="external REST storyboard replacement did not invalidate the open speech table",
                )

                cli_env = os.environ.copy()
                cli_env["BDF_STUDIO_DATA_DIR"] = str(data)
                cli_env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
                replaced = subprocess.run(
                    [sys.executable, "-m", "bdf_studio.cli", "set-speech-storyboard", project.id, "--rows-json", json.dumps(second_rows, ensure_ascii=False)],
                    cwd=ROOT,
                    env=cli_env,
                    encoding="utf-8",
                    capture_output=True,
                    timeout=20,
                )
                assert replaced.returncode == 0, replaced.stderr + replaced.stdout
                second_text = page.locator('[data-testid="speech-row-1"] .speech-row-text')
                _wait_for(
                    lambda: page.locator('[data-testid^="speech-row-"]').count() == 2 and second_text.input_value() == "第二行",
                    message="external CLI storyboard replacement did not invalidate the open speech table",
                )
                assert page.locator('[data-testid="speech-row-0"] .speech-row-text').input_value() == "cli replacement row"

                cleared = httpx.put(f"{base}/api/projects/{project.id}/speech/storyboard", json={"rows": []}, timeout=10, headers=loopback_auth_headers())
                assert cleared.status_code == 200, cleared.text
                _wait_for(
                    lambda: page.locator('[data-testid^="speech-row-"]').count() == 0,
                    message="external empty storyboard replacement did not clear the open speech table",
                )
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
