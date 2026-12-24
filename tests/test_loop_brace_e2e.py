import os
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
ARTIFACTS = ROOT / "artifacts/e2e_screenshots/loop_brace_qa"


def wait_health(base: str):
    deadline = time.time() + 10
    while time.time() < deadline:
        try:
            if httpx.get(f"{base}/api/health", timeout=0.5, headers=loopback_auth_headers()).status_code == 200:
                return
        except Exception:
            time.sleep(0.1)
    raise RuntimeError("server did not start")


def loop_state(base: str, project_id: str):
    saved = httpx.get(f"{base}/api/projects/{project_id}", headers=loopback_auth_headers()).json()
    return saved.get("metadata", {}).get("playback_loop", {})


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_loop_brace_click_move_resize_and_ctrl_l_selection(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    data = tmp_path / "data"
    render_dir = data / "renders" / "fixture_project"
    render_dir.mkdir(parents=True)
    sr = 48000
    t = np.arange(sr) / sr
    sf.write(render_dir / "clip.wav", (0.1 * np.sin(2 * np.pi * 220 * t)).astype(np.float32), sr)
    project = Project(title="Loop Brace QA")
    project.add_track(Track(name="Lead Vocal"))
    bgm = project.add_track(Track(name="BGM", type=TrackType.ACCOMPANIMENT, color="#2fb996"))
    bgm.clips.append(AudioClip(path=str(render_dir / "clip.wav"), start_ticks=0, duration_ticks=1920, label="fixture"))
    ProjectStore(data / "projects").save(project)

    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(data)
    env["BDF_STUDIO_PORT"] = "8797"
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = "http://127.0.0.1:8797"
    try:
        wait_health(base)
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            page = browser.new_page(viewport={"width": 1400, "height": 900})
            errors = []
            page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
            page.goto(base, wait_until="networkidle")
            page.wait_for_selector(".arrangement-view canvas")
            box = page.locator(".arrangement-view canvas").bounding_box()
            assert box
            x0, y0 = box["x"], box["y"]

            def drag(x1, x2, y=10):
                page.mouse.move(x0 + x1, y0 + y)
                page.mouse.down()
                page.mouse.move(x0 + x2, y0 + y, steps=5)
                page.mouse.up()
                page.wait_for_timeout(650)

            # Dragging the ruler creates an enabled brace: x176/x288 are beats 2/3 at 112px/beat.
            drag(176, 288)
            assert loop_state(base, project.id) == {"start": 480, "end": 960, "enabled": True}
            ARTIFACTS.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(ARTIFACTS / "01_loop_created.png"))

            # A click inside the brace without movement toggles loop mode off.
            page.mouse.click(x0 + 232, y0 + 10)
            page.wait_for_timeout(650)
            assert loop_state(base, project.id)["enabled"] is False

            # Edge drags resize exactly; resizing also makes the adjusted brace active.
            drag(288, 400)
            assert loop_state(base, project.id) == {"start": 480, "end": 1440, "enabled": True}
            drag(176, 120)
            assert loop_state(base, project.id) == {"start": 240, "end": 1440, "enabled": True}

            # Interior drag moves the whole brace by the same musical delta.
            drag(260, 372)
            assert loop_state(base, project.id) == {"start": 720, "end": 1920, "enabled": True}
            page.screenshot(path=str(ARTIFACTS / "02_loop_moved.png"))

            # Ctrl/⌘+L exits an active loop. With a selected clip, it derives the brace from the real clip selection.
            page.keyboard.press("Control+l")
            page.wait_for_timeout(650)
            assert loop_state(base, project.id)["enabled"] is False
            page.mouse.click(x0 + 220, y0 + 95)
            page.wait_for_timeout(200)
            page.keyboard.press("Control+l")
            page.wait_for_timeout(650)
            assert loop_state(base, project.id) == {"start": 0, "end": 1920, "enabled": True}
            page.keyboard.press("Control+l")
            page.wait_for_timeout(650)
            assert loop_state(base, project.id)["enabled"] is False
            page.screenshot(path=str(ARTIFACTS / "03_loop_ctrl_l.png"))
            assert errors == []
            browser.close()
    finally:
        server.kill()
        server.wait(timeout=5)
