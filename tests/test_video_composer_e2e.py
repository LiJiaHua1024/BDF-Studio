import json
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest

from bdf_studio.core.models import Project, Track
from bdf_studio.core.project_store import ProjectStore
from bdf_studio.core.video import import_video_clip
from tests.browser_utils import (
    default_browser_executable,
    dismiss_first_run_welcome,
    open_studio_tab,
)
from tests.test_video_track_e2e import fixture_video, wait_health

ROOT = Path(__file__).resolve().parent.parent


def open_video_composer(page):
    """Stage 4A moved the Video Composer out of the video monitor into AI Tools > Video Scoring."""
    open_studio_tab(page, "ai")
    head = page.locator(".ai-accordion-head", has_text="Video Scoring")
    if head.get_attribute("aria-expanded") != "true":
        head.click()
    page.wait_for_selector(".video-composer-body", timeout=6000)
    return head


def fetch_json(url: str):
    with urllib.request.urlopen(url, timeout=4) as response:
        return json.loads(response.read().decode("utf-8"))


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_video_composer_browser_music_scoring_and_sessions(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    data = tmp_path / "data"
    media = data / "uploads"
    project = Project(title="Video Composer E2E")
    project.add_track(Track(name="Vocal 1"))
    source = fixture_video(tmp_path / "composer-source.mp4", duration=1.6, frequency=440)
    clip = import_video_clip(project, source, media, 0)
    project.metadata["playback_loop"] = {"start": 0, "end": 960, "enabled": True}
    ProjectStore(data / "projects").save(project)

    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(data)
    env["BDF_STUDIO_PORT"] = "8933"
    env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
    artifacts = ROOT / "artifacts" / "e2e_screenshots" / "video_composer_e2e"
    artifacts.mkdir(parents=True, exist_ok=True)
    server_stdout = open(artifacts / "server.stdout.log", "w")
    server_stderr = open(artifacts / "server.stderr.log", "w")
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=server_stdout, stderr=server_stderr)
    base = "http://127.0.0.1:8933"
    try:
        wait_health(base)
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            page = browser.new_page(viewport={"width": 1500, "height": 950})
            errors = []
            page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
            dismiss_first_run_welcome(page)
            page.goto(f"{base}/?videocomposerqa={time.time()}", wait_until="networkidle")
            page.wait_for_selector(".video-lane canvas", timeout=8000)
            head = open_video_composer(page)

            assert "Video Scoring" in head.inner_text()
            assert "Full video" in page.locator(".video-composer-range-text").inner_text()
            # Stage 4A removed the disabled "Sound effects" mode placeholder: the composer only offers
            # local music cues, and with Flash hidden the only backend is ACE-Step (no backend picker).
            assert page.locator(".video-composer-generate").inner_text() == "Generate music cue"
            assert page.locator('.video-composer-body [aria-label="Video composer backend"]').count() == 0
            page.locator(".video-composer-loop-toggle").check()
            assert "Loop range" in page.locator(".video-composer-range-text").inner_text()
            page.locator(".video-composer-prompt").fill("brooding piano pulse for the moving test pattern")
            page.locator(".video-composer-generate").click()
            page.wait_for_selector(".video-composer-message.user", timeout=6000)
            user_text = page.locator(".video-composer-message.user").inner_text()
            assert "brooding piano pulse" in user_text
            assistant = page.locator(".video-composer-message.assistant").first
            assert "does not perform semantic frame understanding" in assistant.inner_text()
            assert "scene changes" in page.locator(".video-composer-analysis").first.inner_text()
            # The job status line is "<status> <percent>%" since Stage 4A dropped the middle-dot separator.
            page.wait_for_function("() => [...document.querySelectorAll('.video-composer-job-status')].some(el => el.textContent.trim() === 'completed 100%')", timeout=25000)

            project_id = page.evaluate("() => localStorage.getItem('bdf_studio_current_project_id')")
            deadline = time.time() + 8
            generated = None
            while time.time() < deadline:
                payload = fetch_json(f"{base}/api/projects/{project_id}")
                generated = [clip for track in payload["tracks"] for clip in track.get("clips", []) if clip.get("label") == "Generated instrumental"]
                if generated:
                    break
                time.sleep(0.25)
            assert generated, "generated music cue was not integrated as an editable timeline clip"
            assert generated[-1]["start_ticks"] == 0
            assert generated[-1]["duration_ticks"] == 960
            sessions = payload["metadata"]["video_composer_sessions"]
            assert len(sessions) == 1
            assert len(sessions[0]["messages"]) == 2

            # + creates a distinct direction, and the clock history reopens the prior session.
            page.locator(".video-composer-new").click()
            page.wait_for_function("() => document.body.textContent.includes('Session 2')", timeout=6000)
            assert page.locator(".video-composer-message").count() == 0
            page.locator(".video-composer-history-toggle").click()
            options = page.locator(".video-composer-history option")
            assert options.count() == 2
            first_value = options.nth(0).get_attribute("value")
            page.locator(".video-composer-history").select_option(first_value)
            page.wait_for_selector(".video-composer-message.user", timeout=4000)
            assert "brooding piano pulse" in page.locator(".video-composer-message.user").first.inner_text()

            # Reload proves project-persisted chat history rather than a transient panel illusion.
            page.reload(wait_until="networkidle")
            page.wait_for_selector(".video-lane canvas", timeout=8000)
            open_video_composer(page)
            page.wait_for_selector(".video-composer-message.user", timeout=6000)
            assert "brooding piano pulse" in page.locator(".video-composer-message.user").first.inner_text()

            page.screenshot(path=str(artifacts / "video-composer.png"), full_page=False)
            (artifacts / "results.json").write_text(json.dumps({
                "clip_duration_ticks": clip.duration_ticks,
                "generated_start_ticks": generated[-1]["start_ticks"],
                "generated_duration_ticks": generated[-1]["duration_ticks"],
                "session_count": 2,
                "reloaded_history_visible": True,
                "console_errors": errors,
            }, indent=2), encoding="utf-8")
            assert errors == []
            browser.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=4)
        except subprocess.TimeoutExpired:
            server.kill()
