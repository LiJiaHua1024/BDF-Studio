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
import soundfile as sf

from bdf_studio.core.models import AudioClip, Project, Track, TrackType
from bdf_studio.core.project_store import ProjectStore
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
def test_cli_template_save_delete_invalidate_open_project_manager_without_reload(tmp_path):
    pytest.importorskip("playwright.sync_api")
    from playwright.sync_api import sync_playwright

    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    data = tmp_path / "data"
    (data / "uploads").mkdir(parents=True, exist_ok=True)
    source = data / "uploads" / "template-source.wav"
    sr = 22050
    sf.write(str(source), (np.ones((sr // 2, 1)) * 0.1).astype(np.float32), sr)
    project = Project(title="Template Sync Source")
    track = Track(name="Audio", type=TrackType.AUDIO)
    track.clips.append(AudioClip(path=str(source), start_ticks=0, duration_ticks=960))
    project.tracks.append(track)
    ProjectStore(data / "projects").save(project)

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
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            try:
                page = browser.new_page(viewport={"width": 1400, "height": 900})
                errors = []
                page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
                page.goto(base + "/?qa=template-library-sync", wait_until="networkidle")
                page.wait_for_selector("button.project-action", timeout=8000)
                page.locator("button.project-action").click()
                # Templates sit behind their own tab in the project manager.
                page.locator(".project-manager-tab", has_text="Templates").click()
                page.wait_for_selector(".template-library-panel", timeout=8000)
                assert page.locator(".template-library-row", has_text="External Template").count() == 0

                saved = subprocess.run(
                    [sys.executable, "-m", "bdf_studio.cli", "save-template", project.id, "--name", "External Template"],
                    cwd=ROOT,
                    env=cli_env,
                    encoding="utf-8",
                    capture_output=True,
                    timeout=20,
                )
                assert saved.returncode == 0, saved.stderr + saved.stdout
                template = json.loads(saved.stdout)
                row = page.locator(".template-library-row", has_text="External Template")
                _wait_for(lambda: row.count() == 1, message="CLI-saved template did not appear in the open project manager")

                deleted = subprocess.run(
                    [sys.executable, "-m", "bdf_studio.cli", "delete-template", template["id"]],
                    cwd=ROOT,
                    env=cli_env,
                    encoding="utf-8",
                    capture_output=True,
                    timeout=20,
                )
                assert deleted.returncode == 0, deleted.stderr + deleted.stdout
                _wait_for(lambda: row.count() == 0, message="CLI-deleted template did not disappear from the open project manager")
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
