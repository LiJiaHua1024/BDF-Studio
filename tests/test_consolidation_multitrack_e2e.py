import os
import subprocess
import sys
import time
from pathlib import Path

import httpx
import numpy as np
import pytest
import soundfile as sf

from bdf_studio.core.models import AudioClip, Project, TimedLyric, Track, TrackType
from bdf_studio.core.project_store import ProjectStore
from tests.browser_utils import default_browser_executable, loopback_auth_headers

ROOT = Path(__file__).resolve().parent.parent
ARTIFACTS = ROOT / "artifacts" / "e2e_screenshots" / "consolidation_multitrack_qa"
PPQ = 480
PX_PER_BEAT = 112
LABEL_WIDTH = 0  # the arrangement canvas has no label gutter; the track rail is a separate element
ROW_HEIGHT = 62
RULER_HEIGHT = 24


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


def row_y(index: int) -> float:
    return RULER_HEIGHT + index * ROW_HEIGHT + 8


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_consolidate_simultaneous_multitrack_selection_browser(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    data = tmp_path / "data"
    sr = 24000
    t = np.arange(sr * 2) / sr
    audio = (0.12 * np.sin(2 * np.pi * 220 * t)).astype(np.float32)
    source = tmp_path / "source.wav"
    sf.write(str(source), audio, sr)

    project = Project(title="Consolidation Multitrack QA", ppq=480)
    project.add_track(Track(name="Guide Vocal", type=TrackType.VOCAL))
    first_track = project.add_track(Track(name="Audio A", type=TrackType.AUDIO, color="#e45c7a"))
    second_track = project.add_track(Track(name="Accompaniment B", type=TrackType.ACCOMPANIMENT, color="#2fb996"))
    for index, track in enumerate((first_track, second_track)):
        track.clips.append(AudioClip(
            path=str(source),
            start_ticks=0,
            duration_ticks=960,
            label=f"{track.name} first",
            transcribed_lyrics=[TimedLyric(text="la", start=0.1, end=0.35)] if index == 0 else [],
        ))
        track.clips.append(AudioClip(path=str(source), start_ticks=1440, duration_ticks=480, label=f"{track.name} second"))
    store = ProjectStore(data / "projects")
    store.save(project)

    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(data)
    env["BDF_STUDIO_PORT"] = "8848"
    env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = "http://127.0.0.1:8848"
    try:
        wait_health(base)
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            page = browser.new_page(viewport={"width": 1400, "height": 900})
            errors = []
            page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
            page.goto(base + "/?qa=consolidation-multitrack", wait_until="networkidle")
            page.wait_for_timeout(1000)
            box = page.locator(".arrangement-view canvas").bounding_box()
            assert box

            page.keyboard.down("Control")
            for row in (1, 2):
                for tick in (480, 1680):
                    page.mouse.click(box["x"] + x_for_tick(tick), box["y"] + row_y(row))
            page.keyboard.up("Control")
            page.wait_for_timeout(250)
            page.keyboard.press("Control+J")

            deadline = time.time() + 10
            saved = None
            while time.time() < deadline:
                saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
                counts = [len(saved["tracks"][index].get("clips", [])) for index in (1, 2)]
                if counts == [1, 1]:
                    break
                time.sleep(0.2)
            assert saved is not None
            assert [len(saved["tracks"][index].get("clips", [])) for index in (1, 2)] == [1, 1]
            for index in (1, 2):
                clip = saved["tracks"][index]["clips"][0]
                assert clip["start_ticks"] == 0
                assert clip["duration_ticks"] == 1920
                assert clip["offset_ticks"] == 0
                assert clip["processing_history"][0]["operation"] == "consolidate"
                info = sf.info(clip["path"])
                assert info.frames > 0
                assert info.samplerate == 48000
            assert [(item["text"], item["start"], item["end"]) for item in saved["tracks"][1]["clips"][0]["transcribed_lyrics"]] == [("la", 0.1, 0.35)]
            assert "Consolidated 4 clips" in page.locator(".arrangement-tool-feedback").inner_text()

            ARTIFACTS.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(ARTIFACTS / "01_consolidated_multitrack.png"), full_page=True)
            assert errors == []
            browser.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=4)
        except subprocess.TimeoutExpired:
            server.kill()
