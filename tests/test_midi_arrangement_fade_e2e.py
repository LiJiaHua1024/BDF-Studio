import os
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from bdf_studio.core.midi_clips import create_midi_clip, create_midi_track, replace_midi_clip_notes
from bdf_studio.core.models import Project
from bdf_studio.core.project_store import ProjectStore
from tests.browser_utils import default_browser_executable, loopback_auth_headers

ROOT = Path(__file__).resolve().parent.parent
ARTIFACTS = ROOT / "artifacts/e2e_screenshots/midi_fade_qa"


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
def test_midi_clip_fades_and_crossfade_browser_workflow(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    data = tmp_path / "data"
    project = Project(title="MIDI Fade QA", ppq=480)
    track = create_midi_track(project, "Keys")
    first = create_midi_clip(project, track.id, 0, 1920, "First")
    second = create_midi_clip(project, track.id, 960, 1920, "Second")
    replace_midi_clip_notes(project, first.id, [{"start_ticks": 0, "duration_ticks": 1920, "pitch": 60, "velocity": 110}])
    replace_midi_clip_notes(project, second.id, [{"start_ticks": 0, "duration_ticks": 1920, "pitch": 64, "velocity": 100}])
    store = ProjectStore(data / "projects")
    store.save(project)

    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(data)
    env["BDF_STUDIO_PORT"] = "8814"
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = "http://127.0.0.1:8814"
    try:
        wait_health(base)
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            page = browser.new_page(viewport={"width": 1400, "height": 900})
            errors = []
            page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
            page.goto(base, wait_until="networkidle")
            page.wait_for_timeout(1000)
            box = page.locator(".arrangement-view canvas").bounding_box()
            assert box

            # Top-corner fade handles: half a beat inward on both sides of the first-row clip.
            page.mouse.move(box["x"] + 64, box["y"] + 29)
            page.mouse.down()
            page.mouse.move(box["x"] + 120, box["y"] + 29, steps=4)
            page.mouse.up()
            page.mouse.move(box["x"] + 512, box["y"] + 29)
            page.mouse.down()
            page.mouse.move(box["x"] + 456, box["y"] + 29, steps=4)
            page.mouse.up()
            clip = {"fade_in_ticks": 0, "fade_out_ticks": 0}
            for _ in range(30):
                saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
                clip = next(item for item in saved["tracks"][0]["midi_clips"] if item["name"] == "First")
                if (clip["fade_in_ticks"], clip["fade_out_ticks"]) == (240, 240):
                    break
                page.wait_for_timeout(100)
            assert (clip["fade_in_ticks"], clip["fade_out_ticks"]) == (240, 240)

            page.reload(wait_until="networkidle")
            page.wait_for_timeout(750)
            saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
            clip = next(item for item in saved["tracks"][0]["midi_clips"] if item["name"] == "First")
            assert (clip["fade_in_ticks"], clip["fade_out_ticks"]) == (240, 240)
            assert page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth") == 0

            page.evaluate(
                """() => {
                  window.__bdfStudioMidiCurves = []
                  window.__bdfStudioOriginalCurve ||= AudioParam.prototype.setValueCurveAtTime
                  const original = window.__bdfStudioOriginalCurve
                  AudioParam.prototype.setValueCurveAtTime = function(curve, startTime, duration) {
                    window.__bdfStudioMidiCurves.push({ first: curve[0], middle: curve[Math.floor(curve.length / 2)], last: curve[curve.length - 1], duration })
                    return original.call(this, curve, startTime, duration)
                  }
                }"""
            )
            page.locator('.play-button').click()
            page.wait_for_timeout(350)
            page.locator('button[title="Stop"]').click()
            curves = page.evaluate("() => window.__bdfStudioMidiCurves")
            assert curves
            assert any(item["first"] < 0.01 and item["middle"] > 0.2 for item in curves)

            # Coincident overlap handles form one complementary crossfade handle rather than
            # making the lower outgoing clip unreachable. At 120 BPM 1440 ticks is x=400.
            first_id = next(item["id"] for item in saved["tracks"][0]["midi_clips"] if item["name"] == "First")
            second_id = next(item["id"] for item in saved["tracks"][0]["midi_clips"] if item["name"] == "Second")
            for clip_id in (first_id, second_id):
                response = httpx.patch(f"{base}/api/projects/{project.id}/midi-clips/{clip_id}", json={"fade_in_ticks": 480, "fade_out_ticks": 480}, headers=loopback_auth_headers())
                assert response.status_code == 200, response.text
            page.reload(wait_until="networkidle")
            page.wait_for_timeout(700)
            box = page.locator(".arrangement-view canvas").bounding_box()
            assert box
            page.mouse.move(box["x"] + 400, box["y"] + 29)
            page.mouse.down()
            page.mouse.move(box["x"] + 456, box["y"] + 29, steps=4)
            page.mouse.up()
            page.wait_for_timeout(650)
            saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
            clips = {item["name"]: item for item in saved["tracks"][0]["midi_clips"]}
            assert clips["First"]["fade_out_ticks"] == 240
            assert clips["Second"]["fade_in_ticks"] == 720

            ARTIFACTS.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(ARTIFACTS / "01_midi_fades_crossfade.png"), full_page=True)
            assert not errors, errors
            browser.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=3)
        except subprocess.TimeoutExpired:
            server.kill()
