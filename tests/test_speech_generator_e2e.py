import json
import os
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from bdf_studio.core.audio import read_audio
from bdf_studio.core.models import Project
from bdf_studio.core.project_store import ProjectStore
from tests.browser_utils import default_browser_executable, loopback_auth_headers, open_studio_tab

ROOT = Path(__file__).resolve().parent.parent
ARTIFACTS = ROOT / "artifacts" / "e2e_screenshots" / "speech_generator_qa"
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


def wait_speech_job(base: str):
    deadline = time.time() + 12
    while time.time() < deadline:
        jobs = httpx.get(f"{base}/api/jobs", timeout=3, headers=loopback_auth_headers()).json()
        job = next((item for item in jobs if item.get("mode") == "speech_generate" and item.get("status") == "completed" and item.get("output_path")), None)
        if job:
            return job
        time.sleep(0.12)
    raise AssertionError("speech job did not complete")


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_speech_generator_playhead_browser(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    data = tmp_path / "data"
    project = Project(title="Speech Generator QA", ppq=480)
    store = ProjectStore(data / "projects")
    store.save(project)

    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(data)
    env["BDF_STUDIO_PORT"] = "8843"
    env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = "http://127.0.0.1:8843"
    results = {"job": None, "console_errors": []}
    try:
        wait_health(base)
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            try:
                page = browser.new_page(viewport={"width": 1400, "height": 900})
                errors = []
                page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
                page.goto(base + "/?qa=speech-generator", wait_until="networkidle")
                page.wait_for_timeout(900)
                box = page.locator(".arrangement-view canvas").bounding_box()
                assert box
                page.mouse.click(box["x"] + x_for_tick(960), box["y"] + 10)
                page.wait_for_timeout(250)

                open_studio_tab(page, "ai")
                page.locator(".ai-accordion-head", has_text="Speech & Narration").click()
                # M4.3 storyboard flow: import the @mention script into the table, then generate rows.
                page.locator(".speech-script-import > .bdf-disclosure-summary").click()
                page.locator(".speech-script-input").fill("@en_US-lessac-medium Hello from the browser. @zh_CN-huayan-medium 你好，浏览器。")
                page.locator(".speech-parse-button").click()
                page.wait_for_timeout(400)
                rows = page.locator(".speech-storyboard-row")
                assert rows.count() == 2, "script must parse into exactly two storyboard rows"
                rows.nth(0).locator(".speech-row-controls input").nth(0).fill("1.25")
                page.locator(".speech-pitch-slider").fill("2")
                page.locator(".speech-loudness-slider").fill("0.75")
                button = page.locator(".speech-generate-button")
                button.scroll_into_view_if_needed()
                assert button.is_enabled()
                button.click()
                job = wait_speech_job(base)
                assert job["arrangement_start_ticks"] == 960
                assert job["speech_voices"] == ["en_US-lessac-medium", "zh_CN-huayan-medium"]
                assert len(job["speech_rows"]) == 2
                assert job["speech_rows"][0]["speed"] == pytest.approx(1.25)
                assert job["speech_pitch"] == pytest.approx(2.0)
                assert job["speech_loudness"] == pytest.approx(0.75)
                audio, sr = read_audio(Path(job["output_path"]))
                assert len(audio) / sr > 0.5
                saved = httpx.get(f"{base}/api/projects/{project.id}", timeout=3, headers=loopback_auth_headers()).json()
                clip = next(clip for track in saved["tracks"] for clip in track.get("clips", []) if clip.get("created_by_job_id") == job["id"])
                assert clip["start_ticks"] == 960
                assert clip["label"] == "Generated speech"
                assert clip["duration_ticks"] > 240
                results["job"] = {"duration": len(audio) / sr, "clip": clip, "voices": job["speech_voices"]}
                page.screenshot(path=str(ARTIFACTS / "01_speech_generator.png"), full_page=True)

                undo = page.locator('button[aria-label="Undo"]')
                assert not undo.is_disabled(), "fast async speech insertion must remain undoable"
                undo.click()
                deadline = time.time() + 5
                while time.time() < deadline:
                    current = httpx.get(f"{base}/api/projects/{project.id}", timeout=3, headers=loopback_auth_headers()).json()
                    labels = [item.get("label") for track in current["tracks"] for item in track.get("clips", [])]
                    if "Generated speech" not in labels:
                        break
                    time.sleep(0.15)
                else:
                    raise AssertionError("undo did not remove generated speech clip")
                redo = page.locator('button[aria-label="Redo"]')
                assert not redo.is_disabled()
                redo.click()
                deadline = time.time() + 5
                while time.time() < deadline:
                    current = httpx.get(f"{base}/api/projects/{project.id}", timeout=3, headers=loopback_auth_headers()).json()
                    labels = [item.get("label") for track in current["tracks"] for item in track.get("clips", [])]
                    if "Generated speech" in labels:
                        break
                    time.sleep(0.15)
                else:
                    raise AssertionError("redo did not restore generated speech clip")

                page.reload(wait_until="networkidle")
                page.wait_for_timeout(700)
                open_studio_tab(page, "ai")
                assert page.locator(".ai-accordion-head", has_text="Speech & Narration").count() == 1
                persisted = httpx.get(f"{base}/api/projects/{project.id}", timeout=3, headers=loopback_auth_headers()).json()
                assert any(clip.get("label") == "Generated speech" for track in persisted["tracks"] for clip in track.get("clips", []))
                overflow = page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth")
                assert overflow <= 1
                page.screenshot(path=str(ARTIFACTS / "02_speech_generator_reloaded.png"), full_page=True)
            finally:
                browser.close()
        results["console_errors"] = [error for error in errors if "/api/events" not in error and "favicon" not in error]
        assert results["console_errors"] == []
    finally:
        server.terminate()
        try:
            server.wait(timeout=5)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait(timeout=5)
    (ARTIFACTS / "results.json").write_text(json.dumps(results, indent=2))
