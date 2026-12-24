import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from tests.browser_utils import default_browser_executable, loopback_auth_headers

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


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_cli_fx_like_unlike_invalidate_open_library_without_reload(tmp_path):
    pytest.importorskip("playwright.sync_api")
    from playwright.sync_api import sync_playwright

    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    data = tmp_path / "data"
    port = _free_port()
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(data)
    env["BDF_STUDIO_PORT"] = str(port)
    env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = f"http://127.0.0.1:{port}"
    cli_env = os.environ.copy()
    cli_env["BDF_STUDIO_DATA_DIR"] = str(data)
    cli_env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
    try:
        _wait_health(base)
        httpx.post(f"{base}/api/projects", json={"title": "FX sync QA"}, timeout=5, headers=loopback_auth_headers()).raise_for_status()
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            try:
                page = browser.new_page(viewport={"width": 1400, "height": 900})
                errors = []
                page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
                page.goto(base + "/?qa=fx-library-sync", wait_until="networkidle")
                page.wait_for_selector(".track-card", timeout=8000)
                if page.locator(".mixer-panel").count() == 0:
                    page.locator(".mixer-toggle").click()
                    page.wait_for_selector(".mixer-panel", timeout=8000)
                strip = page.locator(".mixer-strip:not(.mixer-chord-strip)").first
                strip.locator("button", has_text="FX").first.click()
                page.wait_for_selector(".mixer-fx-drawer", timeout=8000)
                page.get_by_label("Open FX library").click()
                page.wait_for_selector(".fx-library-modal", timeout=8000)
                page.wait_for_selector('.fx-library-card[data-effect-key="eq3"]', timeout=8000)
                heart = page.locator('.fx-library-card[data-effect-key="eq3"] .fx-like')
                assert "active" not in (heart.get_attribute("class") or "")

                liked = subprocess.run(
                    [sys.executable, "-m", "bdf_studio.cli", "like-fx", "eq3"],
                    cwd=ROOT,
                    env=cli_env,
                    encoding="utf-8",
                    capture_output=True,
                    timeout=20,
                )
                assert liked.returncode == 0, liked.stderr + liked.stdout
                _wait_for(lambda: "active" in (heart.get_attribute("class") or ""), message="CLI-liked FX did not become active in the open library")

                unliked = subprocess.run(
                    [sys.executable, "-m", "bdf_studio.cli", "like-fx", "eq3", "--unlike"],
                    cwd=ROOT,
                    env=cli_env,
                    encoding="utf-8",
                    capture_output=True,
                    timeout=20,
                )
                assert unliked.returncode == 0, unliked.stderr + unliked.stdout
                _wait_for(lambda: "active" not in (heart.get_attribute("class") or ""), message="CLI-unliked FX did not clear in the open library")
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
