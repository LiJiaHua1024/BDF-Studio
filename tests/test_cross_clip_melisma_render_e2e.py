import os
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from tests.browser_utils import default_browser_executable, loopback_auth_headers, open_studio_tab

ROOT = Path(__file__).resolve().parent.parent
ARTIFACTS = ROOT / "artifacts" / "e2e_screenshots" / "cross_clip_melisma_qa"


def wait_health(base: str, timeout: float = 10.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            if httpx.get(f"{base}/api/health", timeout=0.5, headers=loopback_auth_headers()).status_code == 200:
                return
        except Exception:
            time.sleep(0.1)
    raise RuntimeError("test server did not become healthy")


def wait_job(base: str, job_id: str, timeout: float = 10.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        job = httpx.get(f"{base}/api/jobs/{job_id}", timeout=10.0, headers=loopback_auth_headers()).json()
        if job["status"] in {"completed", "failed", "canceled"}:
            return job
        time.sleep(0.12)
    raise AssertionError("render job did not finish")


def wait_vocal_job(base: str, excluded_ids=(), timeout: float = 8.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        jobs = httpx.get(f"{base}/api/jobs", headers=loopback_auth_headers()).json()
        vocal_jobs = [job for job in jobs if job["mode"] == "svs_score" and job["id"] not in set(excluded_ids)]
        if vocal_jobs:
            return wait_job(base, vocal_jobs[0]["id"])
        time.sleep(0.15)
    raise AssertionError("vocal render job did not start")


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_cross_clip_melisma_clip_local_render_cache_browser_slice(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(tmp_path / "data")
    env["BDF_STUDIO_PORT"] = "8883"
    env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = "http://127.0.0.1:8883"
    try:
        wait_health(base)
        project = httpx.post(f"{base}/api/projects", json={"title": "Cross Clip Melisma QA"}, headers=loopback_auth_headers()).json()
        track = project["tracks"][0]
        response = httpx.post(
            f"{base}/api/projects/{project['id']}/tracks/{track['id']}/notes",
            json={"start_ticks": 0, "duration_ticks": 960, "pitch": 60, "lyric": "你", "velocity": 90}, headers=loopback_auth_headers()
        )
        assert response.status_code == 200, response.text
        response = httpx.post(
            f"{base}/api/projects/{project['id']}/tracks/{track['id']}/notes",
            json={"start_ticks": 2400, "duration_ticks": 480, "pitch": 64, "lyric": "呀", "velocity": 90}, headers=loopback_auth_headers()
        )
        assert response.status_code == 200, response.text
        state = httpx.get(f"{base}/api/projects/{project['id']}", headers=loopback_auth_headers()).json()
        track_state = state["tracks"][0]
        source_note = next(note for note in track_state["notes"] if note["start_ticks"] == 0)
        source_clip = next(clip for clip in track_state["vocal_clips"] if clip["start_ticks"] == 0)
        response = httpx.post(
            f"{base}/api/projects/{project['id']}/tracks/{track['id']}/notes/{source_note['id']}/split",
            json={"split_ticks": 480}, headers=loopback_auth_headers()
        )
        assert response.status_code == 200, response.text
        response = httpx.post(
            f"{base}/api/projects/{project['id']}/tracks/{track['id']}/vocal-clips/{source_clip['id']}/split",
            json={"split_ticks": 480}, headers=loopback_auth_headers()
        )
        assert response.status_code == 200, response.text
        state = httpx.get(f"{base}/api/projects/{project['id']}", headers=loopback_auth_headers()).json()
        track_state = state["tracks"][0]
        assert len(track_state["vocal_clips"]) == 3
        continuation_clip = next(clip for clip in track_state["vocal_clips"] if clip["start_ticks"] == 480)
        continuation_note = next(note for note in track_state["notes"] if note["start_ticks"] == 480)
        assert continuation_note["lyric"] == "-"
        assert continuation_note["clip_id"] == continuation_clip["id"]

        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            page = browser.new_page(viewport={"width": 1400, "height": 900})
            errors = []
            failed_requests = []
            page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
            page.on("requestfailed", lambda request: failed_requests.append(request.url) if "/api/events" not in request.url and "/renders/" not in request.url and "/rendered-f0" not in request.url else None)
            page.goto(base + "/?task328=cross-clip-melisma", wait_until="networkidle")
            open_studio_tab(page, "voice")
            page.wait_for_selector(".render-button", timeout=5000)
            page.locator(".render-button").click()
            first_job = wait_vocal_job(base)
            assert first_job["status"] == "completed", first_job
            assert "clip-local 3 clip(s), 0 cache reuse(s)" in first_job["message"]
            state = httpx.get(f"{base}/api/projects/{project['id']}", headers=loopback_auth_headers()).json()
            clips = sorted(state["tracks"][0]["vocal_clips"], key=lambda clip: clip["start_ticks"])
            assert [clip["start_ticks"] for clip in clips] == [0, 480, 2400]
            assert all(clip.get("render_path") and clip.get("render_fingerprint") for clip in clips)
            first_paths = [clip["render_path"] for clip in clips]
            open_studio_tab(page, "ai")
            assert "Using selected vocal render" in page.locator(".ai-source-bar .path-readout").inner_text()
            assert page.get_by_role("button", name="Generate Accompaniment", exact=True).is_enabled()
            ARTIFACTS.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(ARTIFACTS / "01_cross_clip_melisma_rendered.png"), full_page=True)

            open_studio_tab(page, "lyrics")
            lyric_inputs = page.locator(".lyric-correction-row .lyric-cell-input")
            assert lyric_inputs.count() >= 3
            lyric_inputs.nth(0).fill("好")
            page.locator(".lyric-correction-list").click(position={"x": 8, "y": 8})
            deadline = time.time() + 3
            while time.time() < deadline:
                state = httpx.get(f"{base}/api/projects/{project['id']}", headers=loopback_auth_headers()).json()
                if next(note for note in state["tracks"][0]["notes"] if note["start_ticks"] == 0)["lyric"] == "好":
                    break
                time.sleep(0.1)
            assert next(note for note in state["tracks"][0]["notes"] if note["start_ticks"] == 0)["lyric"] == "好"
            open_studio_tab(page, "voice")
            page.locator(".render-button").click()
            second_job = wait_vocal_job(base, excluded_ids=[first_job["id"]])
            assert second_job["status"] == "completed", second_job
            assert "clip-local 3 clip(s), 1 cache reuse(s)" in second_job["message"]
            state = httpx.get(f"{base}/api/projects/{project['id']}", headers=loopback_auth_headers()).json()
            clips = sorted(state["tracks"][0]["vocal_clips"], key=lambda clip: clip["start_ticks"])
            assert clips[0]["render_path"] != first_paths[0]
            assert clips[1]["render_path"] != first_paths[1]
            assert clips[2]["render_path"] == first_paths[2]
            page.screenshot(path=str(ARTIFACTS / "02_dependent_cache_invalidated.png"), full_page=True)
            assert page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth") <= 1
            assert errors == []
            assert failed_requests == []
            browser.close()
    finally:
        server.terminate()
        server.wait(timeout=5)
