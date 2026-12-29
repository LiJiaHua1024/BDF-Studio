import os
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from tests.browser_utils import default_browser_executable, loopback_auth_headers, open_studio_tab

ROOT = Path(__file__).resolve().parent.parent
ARTIFACTS = ROOT / "artifacts" / "e2e_screenshots" / "clip_local_vocal_qa"


def wait_health(base: str, timeout: float = 10.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            if httpx.get(f"{base}/api/health", timeout=0.5, headers=loopback_auth_headers()).status_code == 200:
                return
        except Exception:
            time.sleep(0.1)
    raise RuntimeError("test server did not become healthy")


def wait_job(base: str, job_id: str, timeout: float = 25.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        job = httpx.get(f"{base}/api/jobs/{job_id}", timeout=3.0, headers=loopback_auth_headers()).json()
        if job["status"] in {"completed", "failed", "canceled"}:
            return job
        time.sleep(0.12)
    raise AssertionError("render job did not finish")


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_clip_local_vocal_render_browser_slice(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(tmp_path / "data")
    env["BDF_STUDIO_PORT"] = "8879"
    env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = "http://127.0.0.1:8879"
    try:
        wait_health(base)
        project = httpx.post(f"{base}/api/projects", json={"title": "Clip Local Vocal QA"}, headers=loopback_auth_headers()).json()
        track = project["tracks"][0]
        for payload in [
            {"start_ticks": 0, "duration_ticks": 480, "pitch": 60, "lyric": "你", "velocity": 90},
            {"start_ticks": 1920, "duration_ticks": 480, "pitch": 64, "lyric": "好", "velocity": 90},
            {"start_ticks": 3840, "duration_ticks": 480, "pitch": 67, "lyric": "呀", "velocity": 90},
        ]:
            response = httpx.post(f"{base}/api/projects/{project['id']}/tracks/{track['id']}/notes", json=payload, headers=loopback_auth_headers())
            assert response.status_code == 200, response.text
        state = httpx.get(f"{base}/api/projects/{project['id']}", headers=loopback_auth_headers()).json()
        vocal_clips = state["tracks"][0]["vocal_clips"]
        assert len(vocal_clips) == 3
        # A 480-tick curved span has fractional public 64-piece boundaries. The
        # clip-local renderer must scale local tick units rather than falling back.
        state["tempo_map"] = [
            {"ticks": 0, "bpm": 120, "curve": "step"},
            {"ticks": 480, "bpm": 150, "curve": "linear", "curve_mid_bpm": 90},
        ]
        response = httpx.put(f"{base}/api/projects/{project['id']}", json=state, headers=loopback_auth_headers())
        assert response.status_code == 200, response.text

        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            page = browser.new_page(viewport={"width": 1400, "height": 900})
            errors = []
            failed_requests = []
            page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
            page.on("requestfailed", lambda request: failed_requests.append(request.url) if "/api/events" not in request.url and "/renders/" not in request.url and "/rendered-f0" not in request.url else None)
            page.goto(base + "/?task323=clip-local", wait_until="networkidle")
            open_studio_tab(page, "voice")
            page.wait_for_selector(".render-button", timeout=5000)
            page.locator(".render-button").click()
            deadline = time.time() + 20
            first_job = None
            while time.time() < deadline:
                jobs = httpx.get(f"{base}/api/jobs", headers=loopback_auth_headers()).json()
                vocal_jobs = [job for job in jobs if job["mode"] == "svs_score"]
                if vocal_jobs:
                    first_job = wait_job(base, vocal_jobs[0]["id"])
                    if first_job["status"] == "completed":
                        break
                time.sleep(0.15)
            assert first_job and first_job["status"] == "completed", first_job
            assert "clip-local 3 clip(s), 0 cache reuse(s)" in first_job["message"]
            state = httpx.get(f"{base}/api/projects/{project['id']}", headers=loopback_auth_headers()).json()
            clips = state["tracks"][0]["vocal_clips"]
            assert all(clip.get("render_path") and clip.get("render_fingerprint") for clip in clips)
            first_paths = [clip["render_path"] for clip in clips]
            ARTIFACTS.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(ARTIFACTS / "01_clip_local_rendered.png"), full_page=True)

            open_studio_tab(page, "lyrics")
            lyric_inputs = page.locator(".lyric-correction-row .lyric-cell-input")
            assert lyric_inputs.count() >= 3
            lyric_inputs.nth(2).fill("喂")
            page.locator(".lyric-correction-list").click(position={"x": 8, "y": 8})
            deadline = time.time() + 3
            while time.time() < deadline:
                state = httpx.get(f"{base}/api/projects/{project['id']}", headers=loopback_auth_headers()).json()
                if state["tracks"][0]["notes"][-1]["lyric"] == "喂":
                    break
                time.sleep(0.1)
            assert state["tracks"][0]["notes"][-1]["lyric"] == "喂"
            open_studio_tab(page, "voice")
            page.locator(".render-button").click()
            deadline = time.time() + 20
            second_job = None
            while time.time() < deadline:
                jobs = httpx.get(f"{base}/api/jobs", headers=loopback_auth_headers()).json()
                vocal_jobs = [job for job in jobs if job["mode"] == "svs_score" and job["id"] != first_job["id"]]
                if vocal_jobs:
                    second_job = wait_job(base, vocal_jobs[0]["id"])
                    if second_job["status"] == "completed":
                        break
                time.sleep(0.15)
            assert second_job and second_job["status"] == "completed", second_job
            assert "clip-local 3 clip(s), 2 cache reuse(s)" in second_job["message"]
            state = httpx.get(f"{base}/api/projects/{project['id']}", headers=loopback_auth_headers()).json()
            clips = state["tracks"][0]["vocal_clips"]
            assert clips[0]["render_path"] == first_paths[0]
            assert clips[1]["render_path"] == first_paths[1]
            assert clips[2]["render_path"] != first_paths[2]

            undo_button = page.locator('[data-testid="undo-button"]')
            assert undo_button.is_enabled()
            undo_button.click()
            deadline = time.time() + 3
            while time.time() < deadline:
                state = httpx.get(f"{base}/api/projects/{project['id']}", headers=loopback_auth_headers()).json()
                if state["tracks"][0]["notes"][-1]["lyric"] == "呀":
                    break
                time.sleep(0.1)
            assert state["tracks"][0]["notes"][-1]["lyric"] == "呀"
            page.reload(wait_until="networkidle")
            open_studio_tab(page, "voice")
            page.wait_for_selector(".render-button", timeout=5000)
            state = httpx.get(f"{base}/api/projects/{project['id']}", headers=loopback_auth_headers()).json()
            assert all(clip.get("render_path") for clip in state["tracks"][0]["vocal_clips"])
            page.set_viewport_size({"width": 1100, "height": 760})
            page.wait_for_timeout(350)
            page.screenshot(path=str(ARTIFACTS / "02_narrow_reload.png"), full_page=True)
            assert page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth") <= 1
            assert errors == []
            assert failed_requests == []
            browser.close()
    finally:
        server.terminate()
        server.wait(timeout=5)
