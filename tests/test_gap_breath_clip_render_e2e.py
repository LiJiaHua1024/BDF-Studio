import os
import subprocess
import sys
import time
from pathlib import Path

import httpx
import numpy as np
import pytest
import soundfile as sf

from tests.browser_utils import default_browser_executable, loopback_auth_headers, open_studio_tab

ROOT = Path(__file__).resolve().parent.parent
ARTIFACTS = ROOT / "artifacts" / "e2e_screenshots" / "gap_breath_clip_qa"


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


def assert_fresh_clip_mix_is_vocal2bgm_input(page):
    """The Voice tab must not report a blocking stale render, and the AI tab must accept the track's clip mix."""
    open_studio_tab(page, "voice")
    stale = page.locator(".stale-render-warning")
    if stale.count():
        assert "playback uses updated clip renders" in stale.inner_text()
    assert "Score or voice changed since last render" not in page.locator(".studio-drawer").inner_text()
    open_studio_tab(page, "ai")
    assert "Using selected vocal render" in page.locator(".ai-source-bar .path-readout").inner_text()
    bgm_button = page.get_by_role("button", name="Generate Accompaniment", exact=True)
    assert bgm_button.is_enabled()
    return bgm_button


def put_project(base: str, project: dict):
    response = httpx.put(f"{base}/api/projects/{project['id']}", json=project, timeout=10.0, headers=loopback_auth_headers())
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_gap_breath_clip_local_render_cache_browser_slice(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    sr = 24000
    reference = np.zeros(sr * 2, dtype=np.float32)
    rng = np.random.default_rng(41)
    reference[int(0.15 * sr):int(0.75 * sr)] = rng.normal(0.0, 0.08, int(0.60 * sr)).astype(np.float32)
    reference_path = tmp_path / "gap-breath-reference.wav"
    sf.write(reference_path, reference, sr)

    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(tmp_path / "data")
    env["BDF_STUDIO_PORT"] = "8884"
    env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = "http://127.0.0.1:8884"
    try:
        wait_health(base)
        project = httpx.post(f"{base}/api/projects", json={"title": "Gap Breath Clip QA"}, headers=loopback_auth_headers()).json()
        track = project["tracks"][0]
        for payload in [
            {"start_ticks": 0, "duration_ticks": 480, "pitch": 60, "lyric": "你", "velocity": 90},
            {"start_ticks": 1920, "duration_ticks": 480, "pitch": 64, "lyric": "呀", "velocity": 90},
        ]:
            response = httpx.post(f"{base}/api/projects/{project['id']}/tracks/{track['id']}/notes", json=payload, headers=loopback_auth_headers())
            assert response.status_code == 200, response.text

        with reference_path.open("rb") as handle:
            voice = httpx.post(f"{base}/api/voices", files={"file": ("gap-breath-reference.wav", handle, "audio/wav")}, timeout=10.0, headers=loopback_auth_headers()).json()
        assert voice["path"]

        state = httpx.get(f"{base}/api/projects/{project['id']}", headers=loopback_auth_headers()).json()
        track_state = state["tracks"][0]
        assert len(track_state["vocal_clips"]) == 2
        track_state["reference_voice_path"] = voice["path"]
        track_state["voice_id"] = voice["id"]
        track_state["breaths"] = [{"id": "breath-gap", "start_ticks": 480, "duration_ticks": 240, "intensity": 1.0, "timbre": "natural"}]
        state = put_project(base, state)
        assert state["tracks"][0]["breaths"][0]["start_ticks"] == 480

        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            page = browser.new_page(viewport={"width": 1400, "height": 900})
            errors = []
            failed_requests = []
            page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
            page.on("requestfailed", lambda request: failed_requests.append(request.url) if "/api/events" not in request.url and "/renders/" not in request.url and "/rendered-f0" not in request.url else None)
            page.goto(base + "/?task331=gap-breath", wait_until="networkidle")
            open_studio_tab(page, "voice")
            page.wait_for_selector(".render-button", timeout=5000)
            page.locator(".render-button").click()
            first_job = wait_vocal_job(base)
            assert first_job["status"] == "completed", first_job
            assert "clip-local 2 clip(s), 0 cache reuse(s)" in first_job["message"]
            assert "1 real-donor breath overlay(s)" in first_job["message"]
            state = httpx.get(f"{base}/api/projects/{project['id']}", headers=loopback_auth_headers()).json()
            track_state = state["tracks"][0]
            assert track_state["vocal_render_mode"] == "clip_local"
            clips = sorted(track_state["vocal_clips"], key=lambda clip: clip["start_ticks"])
            assert [clip["start_ticks"] for clip in clips] == [0, 1920]
            assert all(clip.get("render_path") and clip.get("render_fingerprint") for clip in clips)
            first_paths = [clip["render_path"] for clip in clips]
            bgm_button = assert_fresh_clip_mix_is_vocal2bgm_input(page)
            ARTIFACTS.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(ARTIFACTS / "01_gap_breath_clip_local.png"), full_page=True)

            state["tracks"][0]["breaths"][0]["intensity"] = 1.8
            state = put_project(base, state)
            assert state["tracks"][0]["breaths"][0]["intensity"] == pytest.approx(1.8)
            page.wait_for_timeout(500)
            assert bgm_button.is_enabled()
            open_studio_tab(page, "voice")
            page.locator(".render-button").click()
            second_job = wait_vocal_job(base, excluded_ids=[first_job["id"]])
            assert second_job["status"] == "completed", second_job
            assert "clip-local 2 clip(s), 2 cache reuse(s)" in second_job["message"]
            state = httpx.get(f"{base}/api/projects/{project['id']}", headers=loopback_auth_headers()).json()
            clips = sorted(state["tracks"][0]["vocal_clips"], key=lambda clip: clip["start_ticks"])
            assert [clip["render_path"] for clip in clips] == first_paths
            page.wait_for_timeout(500)
            assert_fresh_clip_mix_is_vocal2bgm_input(page)
            page.screenshot(path=str(ARTIFACTS / "02_gap_breath_cache_reused.png"), full_page=True)
            assert page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth") <= 1
            assert errors == []
            assert failed_requests == []
            browser.close()
    finally:
        server.terminate()
        server.wait(timeout=5)
