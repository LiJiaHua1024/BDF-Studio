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
from tests.browser_utils import default_browser_executable, loopback_auth_headers, open_studio_tab

ROOT = Path(__file__).resolve().parent.parent
ARTIFACTS = ROOT / "artifacts" / "e2e_screenshots" / "add_layer_selection_qa"
PPQ = 480
PX_PER_BEAT = 112
LABEL_WIDTH = 0  # the arrangement canvas has no label gutter; the track rail is a separate element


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
def test_add_layer_to_arrangement_time_selection_browser(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    data = tmp_path / "data"
    source = tmp_path / "source.wav"
    sf.write(str(source), np.zeros(24000 * 4, dtype=np.float32), 24000)
    project = Project(title="Add Layer Selection QA", ppq=480)
    track = project.add_track(Track(name="Reference", type=TrackType.ACCOMPANIMENT))
    source_clip = AudioClip(path=str(source), start_ticks=480, duration_ticks=3840, label="Reference clip")
    track.clips.append(source_clip)
    store = ProjectStore(data / "projects")
    store.save(project)

    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(data)
    env["BDF_STUDIO_PORT"] = "8837"
    env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = "http://127.0.0.1:8837"
    try:
        wait_health(base)
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            page = browser.new_page(viewport={"width": 1400, "height": 900})
            errors = []
            page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
            page.goto(base + "/?qa=add-layer-selection", wait_until="networkidle")
            page.wait_for_timeout(900)
            box = page.locator(".arrangement-view canvas").bounding_box()
            assert box

            # Select the arrangement source clip so the render panel has explicit
            # arrangement context rather than an unattached upload path.
            page.mouse.click(box["x"] + x_for_tick(960), box["y"] + 35)
            page.wait_for_timeout(250)

            # Alt-drag exactly one second (960 ticks at the default 120 BPM) inside
            # the visible clip span: arrangement 1s–2s maps to source 0.5s–1.5s.
            page.keyboard.down("Alt")
            page.mouse.move(box["x"] + x_for_tick(960), box["y"] + 41)
            page.mouse.down()
            page.mouse.move(box["x"] + x_for_tick(1920), box["y"] + 41, steps=8)
            page.mouse.up()
            page.keyboard.up("Alt")
            page.wait_for_timeout(250)

            open_studio_tab(page, "ai")
            page.locator(".instrument-layer-select").select_option("strings")
            button = page.locator(".add-layer-selection-button")
            assert button.is_enabled()
            assert "Selection: 1.0–2.0s" in page.locator(".layer-selection-source").inner_text()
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
            assert generated["start_ticks"] == 960
            assert generated["duration_ticks"] == 960
            assert generated["label"] == "Strings layer"
            jobs = httpx.get(f"{base}/api/jobs", headers=loopback_auth_headers()).json()
            job = next(item for item in jobs if item["id"] == generated["created_by_job_id"])
            assert job["start_s"] == pytest.approx(1.0)
            assert job["end_s"] == pytest.approx(2.0)
            assert job["source_start_s"] == pytest.approx(0.5)
            assert job["source_end_s"] == pytest.approx(1.5)

            ARTIFACTS.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(ARTIFACTS / "01_add_layer_time_selection.png"), full_page=True)
            assert page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth") <= 1
            assert errors == []
            browser.close()
    finally:
        server.terminate()
        server.wait(timeout=5)
