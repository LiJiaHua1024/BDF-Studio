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
ARTIFACTS = ROOT / "artifacts" / "e2e_screenshots" / "arrangement_multi_delete"
PPQ = 480
PX_PER_BEAT = 112
LABEL_WIDTH = 64


def unused_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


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
def test_ctrl_additive_multi_selected_audio_clips_delete_together(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    data = tmp_path / "data"
    wav = tmp_path / "multi-delete.wav"
    sr = 22050
    t = np.arange(sr * 2) / sr
    sf.write(wav, (0.12 * np.sin(2 * np.pi * 220 * t)).astype(np.float32), sr)
    project = Project(title="Arrangement Multi Delete QA", ppq=PPQ)
    track = Track(name="Audio", type=TrackType.AUDIO)
    project.tracks.append(track)
    track.clips.append(AudioClip(path=str(wav), start_ticks=0, duration_ticks=960, label="A"))
    track.clips.append(AudioClip(path=str(wav), start_ticks=1200, duration_ticks=960, label="B"))
    store = ProjectStore(data / "projects")
    store.save(project)

    port = unused_port()
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(data)
    env["BDF_STUDIO_PORT"] = str(port)
    env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = f"http://127.0.0.1:{port}"
    errors = []
    try:
        wait_health(base)
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            page = browser.new_page(viewport={"width": 1500, "height": 850})
            page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
            page.goto(base + "/?qa=arrangement-multi-delete", wait_until="networkidle")
            page.wait_for_timeout(1000)
            box = page.locator(".arrangement-view canvas").bounding_box()
            assert box

            def canvas_x(ticks: int) -> float:
                return box["x"] + LABEL_WIDTH + (ticks / PPQ) * PX_PER_BEAT

            upper_body_y = box["y"] + 32
            page.mouse.move(canvas_x(480), upper_body_y)
            page.mouse.click(canvas_x(480), upper_body_y)
            page.wait_for_timeout(160)
            page.keyboard.down("Control")
            page.mouse.click(canvas_x(1680), upper_body_y)
            page.keyboard.up("Control")
            page.wait_for_timeout(160)
            page.mouse.move(canvas_x(1680), upper_body_y)
            page.keyboard.press("Delete")

            deadline = time.time() + 5
            final_count = None
            while time.time() < deadline:
                saved = httpx.get(f"{base}/api/projects/{project.id}", timeout=3, headers=loopback_auth_headers()).json()
                final_count = len(saved["tracks"][0]["clips"])
                if final_count == 0:
                    break
                time.sleep(0.12)
            assert final_count == 0, "Delete must remove the complete additive audio-clip selection, not only the stale single-clip range"
            ARTIFACTS.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(ARTIFACTS / "01_multi_delete.png"), full_page=True)
            (ARTIFACTS / "results.json").write_text(json.dumps({"final_clip_count": final_count, "console_errors": errors}, indent=2))
            assert not [error for error in errors if "favicon" not in error]
            browser.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=5)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait(timeout=5)
