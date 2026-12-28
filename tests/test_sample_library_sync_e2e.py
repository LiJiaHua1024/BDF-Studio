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

from bdf_studio.core.models import AudioClip, Track, TrackType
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


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_cli_sample_save_delete_invalidate_open_creative_library_without_reload(tmp_path):
    pytest.importorskip("playwright.sync_api")
    from playwright.sync_api import sync_playwright

    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    data = tmp_path / "data"
    store = ProjectStore(data / "projects")
    project = store.create("Sample library sync")
    audio_path = tmp_path / "sample_source.wav"
    sf.write(str(audio_path), (np.ones((12000, 1)) * 0.1).astype(np.float32), 24000)
    track = Track(name="bed", type=TrackType.AUDIO)
    track.clips.append(AudioClip(path=str(audio_path), start_ticks=0, duration_ticks=960, label="bed"))
    project.tracks.append(track)
    store.save(project)
    clip_id = track.clips[0].id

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
                page = browser.new_page(viewport={"width": 1320, "height": 900})
                errors = []
                page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
                page.goto(base + "/?qa=sample-library-sync", wait_until="networkidle")
                page.wait_for_timeout(700)
                open_studio_tab(page, "library")
                page.wait_for_selector(".sample-list", timeout=8000)
                assert page.locator('[data-testid^="sample-row-"]').count() == 0

                saved = subprocess.run(
                    [sys.executable, "-m", "bdf_studio.cli", "save-audio-sample", project.id, clip_id, "--name", "external sample"],
                    cwd=ROOT,
                    env=cli_env,
                    encoding="utf-8",
                    capture_output=True,
                    timeout=20,
                )
                assert saved.returncode == 0, saved.stderr + saved.stdout
                sample = json.loads(saved.stdout)
                row = page.locator(f'[data-testid="sample-row-{sample["id"]}"]')
                _wait_for(lambda: row.count() == 1, message="CLI-saved sample did not appear in the open creative library")
                assert row.locator("strong").inner_text() == "external sample"

                deleted = subprocess.run(
                    [sys.executable, "-m", "bdf_studio.cli", "delete-sample", sample["id"]],
                    cwd=ROOT,
                    env=cli_env,
                    encoding="utf-8",
                    capture_output=True,
                    timeout=20,
                )
                assert deleted.returncode == 0, deleted.stderr + deleted.stdout
                _wait_for(lambda: row.count() == 0, message="CLI-deleted sample did not disappear from the open creative library")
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
