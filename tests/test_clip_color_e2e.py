import os
import subprocess
import sys
import time
from pathlib import Path

import httpx
import numpy as np
import pytest
import soundfile as sf

from bdf_studio.core.midi_clips import create_midi_clip, create_midi_track, replace_midi_clip_notes
from bdf_studio.core.models import AudioClip, Project, Track, TrackType
from bdf_studio.core.project_store import ProjectStore
from tests.browser_utils import default_browser_executable, loopback_auth_headers

ROOT = Path(__file__).resolve().parent.parent
ARTIFACTS = ROOT / "artifacts/e2e_screenshots/clip_color_qa"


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
def test_audio_and_midi_clip_color_overrides_browser(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")
    data = tmp_path / "data"
    source = tmp_path / "fixture.wav"
    sr = 24000
    t = np.arange(sr) / sr
    sf.write(source, (0.08 * np.sin(2 * np.pi * 220 * t)).astype(np.float32), sr)

    project = Project(title="Clip Color QA", ppq=480)
    audio_track = project.add_track(Track(name="Audio", type=TrackType.AUDIO, color="#ff8f5a", voice_id="", language=""))
    audio_track.clips.append(AudioClip(path=str(source), start_ticks=0, duration_ticks=960, label="Take"))
    midi_track = create_midi_track(project, "Keys")
    midi = create_midi_clip(project, midi_track.id, 0, 960, "Riff")
    replace_midi_clip_notes(project, midi.id, [{"start_ticks": 0, "duration_ticks": 480, "pitch": 60, "velocity": 100}])
    store = ProjectStore(data / "projects")
    store.save(project)

    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(data)
    env["BDF_STUDIO_PORT"] = "8816"
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = "http://127.0.0.1:8816"
    try:
        wait_health(base)
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            page = browser.new_page(viewport={"width": 1400, "height": 900})
            errors = []
            page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
            page.goto(base, wait_until="networkidle")
            page.wait_for_timeout(900)
            box = page.locator(".arrangement-view canvas").bounding_box()
            assert box

            page.mouse.click(box["x"] + 150, box["y"] + 41, button="right")
            page.get_by_title("Clip color #e45c7a").click()
            page.wait_for_timeout(550)
            saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
            assert saved["tracks"][0]["clips"][0]["color"] == "#e45c7a"

            page.mouse.click(box["x"] + 150, box["y"] + 95, button="right")
            page.get_by_title("Clip color #46a3ff").click()
            page.wait_for_timeout(550)
            saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
            assert saved["tracks"][1]["midi_clips"][0]["color"] == "#46a3ff"
            page.keyboard.press("Control+z")
            page.wait_for_timeout(500)
            saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
            assert saved["tracks"][1]["midi_clips"][0].get("color") is None
            page.keyboard.press("Control+y")
            page.wait_for_timeout(500)
            saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
            assert saved["tracks"][1]["midi_clips"][0]["color"] == "#46a3ff"

            page.reload(wait_until="networkidle")
            page.wait_for_timeout(700)
            saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
            assert saved["tracks"][0]["clips"][0]["color"] == "#e45c7a"
            assert saved["tracks"][1]["midi_clips"][0]["color"] == "#46a3ff"

            # Resetting the MIDI override restores track-following color.
            box = page.locator(".arrangement-view canvas").bounding_box()
            assert box
            page.mouse.click(box["x"] + 150, box["y"] + 95, button="right")
            page.get_by_title("Follow the current track color").click()
            page.wait_for_timeout(550)
            saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
            assert saved["tracks"][1]["midi_clips"][0].get("color") is None

            assert page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth") == 0
            ARTIFACTS.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(ARTIFACTS / "01_clip_color_overrides.png"), full_page=True)
            assert not errors, errors
            browser.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=3)
        except subprocess.TimeoutExpired:
            server.kill()
