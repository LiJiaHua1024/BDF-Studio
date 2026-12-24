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
from tests.browser_utils import default_browser_executable, open_studio_tab, loopback_auth_headers

ROOT = Path(__file__).resolve().parent.parent
ARTIFACTS = ROOT / "artifacts" / "e2e_screenshots" / "add_vocal_layer_qa"
PPQ = 480
PX_PER_BEAT = 112
LABEL_WIDTH = 64


def wait_health(base: str):
    deadline = time.time() + 10
    while time.time() < deadline:
        try:
            if httpx.get(f"{base}/api/health", timeout=0.5, headers=loopback_auth_headers()).status_code == 200:
                return
        except Exception:
            time.sleep(0.1)
    raise RuntimeError("server did not start")


def x_for_tick(ticks: int) -> float:
    return LABEL_WIDTH + (ticks / PPQ) * PX_PER_BEAT


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_add_backing_vocal_layer_with_lyrics_browser_zh(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    data = tmp_path / "data"
    source = tmp_path / "source.wav"
    sr = 24000
    t = np.arange(sr * 2) / sr
    sf.write(str(source), (0.1 * np.sin(2 * np.pi * 220 * t)).astype(np.float32), sr)
    project = Project(title="Add Vocal Layer QA", ppq=480)
    track = project.add_track(Track(name="Reference", type=TrackType.ACCOMPANIMENT))
    source_clip = AudioClip(path=str(source), start_ticks=0, duration_ticks=1920, label="Reference clip")
    track.clips.append(source_clip)
    store = ProjectStore(data / "projects")
    store.save(project)

    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(data)
    env["BDF_STUDIO_PORT"] = "8849"
    env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = "http://127.0.0.1:8849"
    try:
        wait_health(base)
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            context = browser.new_context(viewport={"width": 1400, "height": 900})
            context.add_init_script("localStorage.setItem('bdf_studio_ui_locale', 'zh-CN')")
            page = context.new_page()
            errors = []
            page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
            page.goto(base + "/?qa=add-vocal-layer", wait_until="networkidle")
            page.wait_for_timeout(900)
            box = page.locator(".arrangement-view canvas").bounding_box()
            assert box
            page.mouse.click(box["x"] + x_for_tick(480), box["y"] + 35)
            page.wait_for_timeout(250)

            open_studio_tab(page, "ai")
            page.locator(".instrument-layer-select").select_option("backing_vocals")
            lyrics_box = page.locator(".instrument-layer-lyrics-input")
            assert lyrics_box.is_visible()
            assert "图层歌词" in page.locator(".instrument-layer-lyrics-label").inner_text()
            button = page.locator(".instrument-layer-button")
            assert button.is_disabled()
            lyrics_box.fill("啦啦啦")
            assert button.is_enabled()
            button.click()

            deadline = time.time() + 20
            generated = None
            while time.time() < deadline:
                saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
                generated = next((clip for item in saved["tracks"] for clip in item.get("clips", []) if clip.get("created_by_job_id")), None)
                if generated:
                    break
                time.sleep(0.15)
            assert generated is not None
            assert generated["label"] == "Backing Vocals layer"
            jobs = httpx.get(f"{base}/api/jobs", headers=loopback_auth_headers()).json()
            job = next(item for item in jobs if item["id"] == generated["created_by_job_id"])
            assert job["music_track"] == "backing_vocals"
            assert job["lyrics"] == "啦啦啦"
            assert job["caption"]

            # Hidden vocal lyrics must not leak into an instrumental layer after switching type.
            page.locator(".instrument-layer-select").select_option("strings")
            assert not page.locator(".instrument-layer-lyrics-input").count()
            page.locator(".instrument-layer-button").click()
            instrumental_generated = None
            deadline = time.time() + 20
            while time.time() < deadline:
                saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
                instrumental_generated = next((clip for item in saved["tracks"] for clip in item.get("clips", []) if clip.get("created_by_job_id") and clip.get("created_by_job_id") != job["id"]), None)
                if instrumental_generated:
                    break
                time.sleep(0.15)
            assert instrumental_generated is not None
            jobs = httpx.get(f"{base}/api/jobs", headers=loopback_auth_headers()).json()
            instrumental_job = next(item for item in jobs if item["id"] == instrumental_generated["created_by_job_id"])
            assert instrumental_job["music_track"] == "strings"
            assert instrumental_job["lyrics"] == ""

            ARTIFACTS.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(ARTIFACTS / "01_backing_vocal_layer.png"), full_page=True)
            assert page.evaluate("document.documentElement.lang") == "zh-CN"
            assert errors == []
            browser.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=4)
        except subprocess.TimeoutExpired:
            server.kill()
