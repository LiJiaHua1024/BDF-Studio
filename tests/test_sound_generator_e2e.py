import json
import os
import subprocess
import sys
import time
from pathlib import Path

import httpx
import numpy as np
import pytest
import soundfile as sf

from bdf_studio.core.audio import read_audio
from bdf_studio.core.models import Project
from bdf_studio.core.project_store import ProjectStore
from tests.browser_utils import default_browser_executable, loopback_auth_headers, open_studio_tab

ROOT = Path(__file__).resolve().parent.parent
ARTIFACTS = ROOT / "artifacts" / "e2e_screenshots" / "sound_generator_qa"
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


def wait_generated_clip(base: str, project_id: str, mode: str):
    deadline = time.time() + 15
    while time.time() < deadline:
        project = httpx.get(f"{base}/api/projects/{project_id}", timeout=3, headers=loopback_auth_headers()).json()
        candidates = [clip for track in project["tracks"] for clip in track.get("clips", []) if clip.get("created_by_job_id")]
        if candidates:
            jobs = httpx.get(f"{base}/api/jobs", timeout=3, headers=loopback_auth_headers()).json()
            by_id = {job["id"]: job for job in jobs}
            for clip in candidates:
                job = by_id.get(clip["created_by_job_id"])
                if job and job.get("mode") == mode and job.get("status") == "completed" and job.get("output_path"):
                    return project, clip, job
        time.sleep(0.15)
    raise AssertionError(f"generated {mode} clip did not complete")


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_sound_generator_time_selection_browser(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    data = tmp_path / "data"
    project = Project(title="Sound Generator QA", ppq=480)
    store = ProjectStore(data / "projects")
    store.save(project)

    reference = tmp_path / "reference-texture.wav"
    sr = 24000
    t = np.arange(int(sr * 1.2)) / sr
    sf.write(str(reference), (0.12 * np.sin(2 * np.pi * 190 * t)).astype(np.float32), sr)

    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(data)
    env["BDF_STUDIO_PORT"] = "8842"
    env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
    env["BDF_STUDIO_CI_FIXTURE_DELAY_SECONDS"] = "2"
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = "http://127.0.0.1:8842"
    results = {"text_job": None, "reference_job": None, "console_errors": []}
    try:
        wait_health(base)
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            page = browser.new_page(viewport={"width": 1400, "height": 900})
            errors = []
            page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
            page.goto(base + "/?qa=sound-generator", wait_until="networkidle")
            page.wait_for_timeout(900)
            page.locator(".tempo-box input").fill("130")
            deadline = time.time() + 4
            undo_enabled = False
            while time.time() < deadline:
                if not page.locator('[data-testid="undo-button"]').is_disabled():
                    undo_enabled = True
                    break
                time.sleep(0.1)
            assert undo_enabled, "BPM edit did not create an undo state"
            box = page.locator(".arrangement-view canvas").bounding_box()
            assert box

            page.mouse.click(box["x"] + x_for_tick(1040), box["y"] + 35)
            page.wait_for_timeout(200)
            page.keyboard.down("Alt")
            page.mouse.move(box["x"] + x_for_tick(1040), box["y"] + 41)
            page.mouse.down()
            page.mouse.move(box["x"] + x_for_tick(3120), box["y"] + 41, steps=8)
            page.mouse.up()
            page.keyboard.up("Alt")
            page.wait_for_timeout(250)

            open_studio_tab(page, "ai")
            page.locator(".ai-accordion-head", has_text="Sound Generator").click()
            assert "1.0–3.0s (2.0s)" in page.locator(".sound-selection-source").inner_text()
            first_example = page.locator(".sound-example-button").first.inner_text()
            page.locator(".sound-example-button").first.click()
            assert page.locator(".sound-prompt-input").input_value() == first_example
            page.locator(".sound-pitch-slider").fill("2")
            page.locator(".sound-loudness-slider").fill("0.75")
            button = page.locator(".sound-generate-button")
            button.scroll_into_view_if_needed()
            assert button.is_enabled()
            button.click()
            saved, text_clip, text_job = wait_generated_clip(base, project.id, "sound_generate")
            assert text_clip["start_ticks"] == 1040
            assert text_clip["duration_ticks"] == 2080
            assert text_clip["label"] == "Generated sound"
            assert text_job["sound_pitch_shift"] == pytest.approx(2.0)
            assert text_job["sound_loudness"] == pytest.approx(0.75)
            audio, output_sr = read_audio(Path(text_job["output_path"]))
            assert len(audio) / output_sr == pytest.approx(2.0, abs=0.03)
            results["text_job"] = {"duration": len(audio) / output_sr, "clip": text_clip, "job_mode": text_job["mode"]}

            page.locator(".sound-reference-input").set_input_files(str(reference))
            page.wait_for_selector(".sound-reference-chip", timeout=3000)
            page.locator(".sound-pitch-slider").fill("0")
            page.locator(".sound-loudness-slider").fill("1")
            page.locator(".sound-generate-button").click()
            saved, reference_clip, reference_job = wait_generated_clip(base, project.id, "sound_generate")
            # The waiter can return the first completed sound job; poll explicitly for a job with source audio.
            deadline = time.time() + 8
            while time.time() < deadline:
                jobs = httpx.get(f"{base}/api/jobs", timeout=3, headers=loopback_auth_headers()).json()
                reference_job = next((job for job in jobs if job.get("mode") == "sound_generate" and job.get("source_audio") and job.get("status") == "completed" and job.get("output_path")), None)
                if reference_job:
                    break
                time.sleep(0.15)
            assert reference_job
            ref_audio, ref_sr = read_audio(Path(reference_job["output_path"]))
            assert len(ref_audio) / ref_sr == pytest.approx(2.0, abs=0.04)
            saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
            reference_clip = next(clip for track in saved["tracks"] for clip in track.get("clips", []) if clip.get("created_by_job_id") == reference_job["id"])
            assert reference_clip["start_ticks"] == 1040
            assert reference_clip["duration_ticks"] == pytest.approx(2080, abs=30)
            results["reference_job"] = {"duration": len(ref_audio) / ref_sr, "clip": reference_clip, "source_end_s": reference_job["source_end_s"]}

            page.screenshot(path=str(ARTIFACTS / "01_sound_generator.png"), full_page=True)

            undo_button = page.locator('[data-testid="undo-button"]')
            redo_button = page.locator('button[aria-label="Redo"]')
            assert not undo_button.is_disabled(), "asynchronous sound insertion must preserve undo history"
            undo_button.click()
            deadline = time.time() + 5
            while time.time() < deadline:
                current = httpx.get(f"{base}/api/projects/{project.id}", timeout=3, headers=loopback_auth_headers()).json()
                labels = [clip.get("label") for track in current["tracks"] for clip in track.get("clips", [])]
                if len(labels) == 1 and current.get("bpm") == pytest.approx(130):
                    break
                time.sleep(0.15)
            else:
                raise AssertionError("first undo did not remove only the latest generated sound")
            undo_button.click()
            deadline = time.time() + 5
            while time.time() < deadline:
                current = httpx.get(f"{base}/api/projects/{project.id}", timeout=3, headers=loopback_auth_headers()).json()
                labels = [clip.get("label") for track in current["tracks"] for clip in track.get("clips", [])]
                if not labels and current.get("bpm") == pytest.approx(130):
                    break
                time.sleep(0.15)
            else:
                raise AssertionError("second undo did not remove the first generated sound while preserving BPM 130")
            undo_button.click()
            deadline = time.time() + 5
            while time.time() < deadline:
                current = httpx.get(f"{base}/api/projects/{project.id}", timeout=3, headers=loopback_auth_headers()).json()
                if current.get("bpm") == pytest.approx(120):
                    break
                time.sleep(0.15)
            else:
                raise AssertionError("third undo did not restore the pre-edit BPM")
            results["undo_sequence"] = "reference insertion -> text insertion -> BPM edit"
            for _ in range(3):
                assert not redo_button.is_disabled()
                redo_button.click()
                page.wait_for_timeout(250)
            deadline = time.time() + 5
            while time.time() < deadline:
                current = httpx.get(f"{base}/api/projects/{project.id}", timeout=3, headers=loopback_auth_headers()).json()
                labels = [clip.get("label") for track in current["tracks"] for clip in track.get("clips", [])]
                if len(labels) == 2 and current.get("bpm") == pytest.approx(130):
                    break
                time.sleep(0.15)
            else:
                raise AssertionError("redo did not restore BPM and both generated sounds")

            page.reload(wait_until="networkidle")
            page.wait_for_timeout(700)
            assert page.locator("text=Sound Generator").count() >= 1
            persisted = httpx.get(f"{base}/api/projects/{project.id}", timeout=3, headers=loopback_auth_headers()).json()
            assert len([clip for track in persisted["tracks"] for clip in track.get("clips", []) if clip.get("label") == "Generated sound"]) == 2
            overflow = page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth")
            assert overflow <= 1
            page.screenshot(path=str(ARTIFACTS / "02_sound_generator_reloaded.png"), full_page=True)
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
