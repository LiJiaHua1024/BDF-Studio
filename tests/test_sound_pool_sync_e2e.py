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

from bdf_studio.core.project_store import ProjectStore
from bdf_studio.core.sound_pool import record_pool_entry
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


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_sound_pool_external_rename_delete_invalidate_open_panel_without_reload(tmp_path):
    pytest.importorskip("playwright.sync_api")
    from playwright.sync_api import sync_playwright

    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    data = tmp_path / "data"
    store = ProjectStore(data / "projects")
    project = store.create("Sound pool sync")
    source = tmp_path / "external_texture.wav"
    sf.write(str(source), (np.ones((12000, 1)) * 0.1).astype(np.float32), 24000)
    entry = record_pool_entry(data, project.id, source, {"name": "original texture", "prompt": "texture", "loop_ready": False})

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
                page.goto(base + "/?qa=soundpool-sync", wait_until="networkidle")
                page.wait_for_timeout(700)
                open_studio_tab(page, "library")
                row = page.locator(f'[data-testid="sound-pool-row-{entry["id"]}"]')
                _wait_for(lambda: row.count() == 1, message="seeded sound pool row never rendered")
                assert row.locator("strong").inner_text() == "original texture"

                rename = httpx.post(
                    f"{base}/api/projects/{project.id}/sound-pool/{entry['id']}/rename",
                    json={"name": "renamed externally"},
                    timeout=10, headers=loopback_auth_headers()
                )
                assert rename.status_code == 200, rename.text
                _wait_for(
                    lambda: row.count() == 1 and row.locator("strong").inner_text() == "renamed externally",
                    message="external REST rename did not invalidate the open sound pool panel",
                )

                cli_env = os.environ.copy()
                cli_env["BDF_STUDIO_DATA_DIR"] = str(data)
                cli_env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
                delete = subprocess.run(
                    [sys.executable, "-m", "bdf_studio.cli", "delete-sound-pool-entry", project.id, entry["id"]],
                    cwd=ROOT,
                    env=cli_env,
                    encoding="utf-8",
                    capture_output=True,
                    timeout=20,
                )
                assert delete.returncode == 0, delete.stderr + delete.stdout
                assert json.loads(delete.stdout)["deleted"] is True
                _wait_for(lambda: row.count() == 0, message="external CLI delete did not invalidate the open sound pool panel")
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


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_cli_generated_sound_entry_appears_in_open_pool_without_reload(tmp_path):
    pytest.importorskip("playwright.sync_api")
    from playwright.sync_api import sync_playwright

    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    data = tmp_path / "data"
    store = ProjectStore(data / "projects")
    project = store.create("Sound pool generation sync")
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
                page.goto(base + "/?qa=soundpool-generation-sync", wait_until="networkidle")
                page.wait_for_timeout(700)
                open_studio_tab(page, "library")
                page.wait_for_selector(".sound-pool", timeout=8000)
                assert page.locator('[data-testid^="sound-pool-row-"]').count() == 0

                cli_env = os.environ.copy()
                cli_env["BDF_STUDIO_DATA_DIR"] = str(data)
                cli_env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
                generated = subprocess.run(
                    [sys.executable, "-m", "bdf_studio.cli", "sound-generate", project.id, "--start", "0", "--end", "1", "--prompt", "external soft impact"],
                    cwd=ROOT,
                    env=cli_env,
                    encoding="utf-8",
                    capture_output=True,
                    timeout=30,
                )
                assert generated.returncode == 0, generated.stderr + generated.stdout
                payload = json.loads(generated.stdout)
                assert payload["status"] == "completed"
                rows = page.locator('[data-testid^="sound-pool-row-"]')
                _wait_for(lambda: rows.count() == 1, message="CLI-generated sound pool entry did not appear in the open panel")
                assert rows.first.locator("strong").inner_text() == "external soft impact"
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
