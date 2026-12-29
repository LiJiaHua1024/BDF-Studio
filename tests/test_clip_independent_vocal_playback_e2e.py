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
from tests.browser_utils import default_browser_executable, loopback_auth_headers

ROOT = Path(__file__).resolve().parent.parent
ARTIFACTS = ROOT / "artifacts" / "e2e_screenshots" / "clip_independent_vocal_qa"


def wait_health(base: str, timeout: float = 25.0):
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
        try:
            job = httpx.get(f"{base}/api/jobs/{job_id}", timeout=5.0, headers=loopback_auth_headers()).json()
        except httpx.HTTPError:
            # The single-process server can briefly stall while rendering; retry polling.
            time.sleep(0.2)
            continue
        if job["status"] in {"completed", "failed", "canceled"}:
            return job
        time.sleep(0.12)
    raise AssertionError("render job did not finish")


def silence_file(path: str):
    audio, sr = read_audio(Path(path))
    sf.write(str(path), np.zeros_like(audio), sr, subtype="PCM_24")


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_clip_independent_vocal_playback_survives_disabled_clip_without_rerender(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(tmp_path / "data")
    env["BDF_STUDIO_PORT"] = "8880"
    env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = "http://127.0.0.1:8880"
    try:
        wait_health(base)
        project = httpx.post(f"{base}/api/projects", json={"title": "Clip Independent Vocal QA"}, headers=loopback_auth_headers()).json()
        track = project["tracks"][0]
        for payload in [
            {"start_ticks": 0, "duration_ticks": 480, "pitch": 60, "lyric": "你", "velocity": 90},
            {"start_ticks": 2880, "duration_ticks": 480, "pitch": 67, "lyric": "呀", "velocity": 90},
        ]:
            response = httpx.post(f"{base}/api/projects/{project['id']}/tracks/{track['id']}/notes", json=payload, headers=loopback_auth_headers())
            assert response.status_code == 200, response.text
        job = httpx.post(f"{base}/api/projects/{project['id']}/render/vocal", json={"track_id": track["id"]}, headers=loopback_auth_headers()).json()
        final = wait_job(base, job["id"])
        assert final["status"] == "completed", final
        state = httpx.get(f"{base}/api/projects/{project['id']}", headers=loopback_auth_headers()).json()
        track_state = state["tracks"][0]
        assert track_state.get("vocal_render_mode") == "clip_local"
        assert len(track_state["vocal_clips"]) == 2
        silence_file(track_state["render_path"])

        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            page = browser.new_page(viewport={"width": 1320, "height": 860})
            errors = []
            failed_requests = []
            media_requests = []
            page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
            page.on("request", lambda request: media_requests.append(request.url) if "/renders/" in request.url else None)
            page.on("requestfailed", lambda request: failed_requests.append(request.url) if "/api/events" not in request.url and "/renders/" not in request.url and "/rendered-f0" not in request.url else None)
            page.goto(base + "/?task324=independent", wait_until="networkidle")
            page.wait_for_selector(".play-button", timeout=5000)
            if page.locator(".mixer-panel").count() == 0:
                page.keyboard.press("m")
                page.wait_for_selector(".mixer-panel", timeout=3000)
            if page.locator(".loudness-values").count() == 0:
                page.locator(".loudness-toggle").click()
                page.wait_for_selector(".loudness-values", timeout=3000)
            page.locator(".play-button").click()
            page.wait_for_timeout(2800)
            loudness = page.locator(".loudness-values").inner_text()
            assert "max −∞" not in loudness and "max -120.0" not in loudness, loudness
            page.locator(".play-button").click()

            second_clip = track_state["vocal_clips"][1]
            response = httpx.post(f"{base}/api/projects/{project['id']}/tracks/{track['id']}/vocal-clips/{second_clip['id']}/disabled", json={"disabled": True}, headers=loopback_auth_headers())
            assert response.status_code == 200, response.text
            page.wait_for_timeout(700)
            page.reload(wait_until="networkidle")
            page.wait_for_selector(".play-button", timeout=5000)
            if page.locator(".mixer-panel").count() == 0:
                page.keyboard.press("m")
                page.wait_for_selector(".mixer-panel", timeout=3000)
            if page.locator(".loudness-values").count() == 0:
                page.locator(".loudness-toggle").click()
                page.wait_for_selector(".loudness-values", timeout=3000)
            page.locator(".play-button").click()
            page.wait_for_timeout(2200)
            loudness = page.locator(".loudness-values").inner_text()
            assert "max −∞" not in loudness and "max -120.0" not in loudness, loudness
            jobs = httpx.get(f"{base}/api/jobs", headers=loopback_auth_headers()).json()
            assert len([item for item in jobs if item["mode"] == "svs_score"]) == 1
            assert len([url for url in media_requests if "/vocal_clip_cache/" in url]) >= 2
            ARTIFACTS.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(ARTIFACTS / "01_independent_playback_disabled_without_rerender.png"), full_page=True)
            page.set_viewport_size({"width": 1000, "height": 740})
            page.wait_for_timeout(300)
            page.screenshot(path=str(ARTIFACTS / "02_narrow_independent_playback.png"), full_page=True)
            assert page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth") <= 1
            assert errors == []
            assert failed_requests == []
            browser.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=5)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait(timeout=5)


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_gap_breath_playback_uses_materialized_independent_mix(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(tmp_path / "data")
    env["BDF_STUDIO_PORT"] = "8882"
    env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = "http://127.0.0.1:8882"
    try:
        wait_health(base)
        rng = np.random.default_rng(340)
        reference_noise = np.zeros(48000 * 2, dtype=np.float32)
        for burst_start in (12000, 24000, 36000):
            reference_noise[burst_start:burst_start + 2400] += (rng.standard_normal(2400) * 0.05).astype(np.float32)
        reference_path = tmp_path / "gap-breath-reference.wav"
        sf.write(str(reference_path), reference_noise, 48000, subtype="PCM_24")
        project = httpx.post(f"{base}/api/projects", json={"title": "Gap Breath Independent Playback QA"}, headers=loopback_auth_headers()).json()
        track = project["tracks"][0]
        for payload in [
            {"start_ticks": 0, "duration_ticks": 480, "pitch": 60, "lyric": "你", "velocity": 90},
            {"start_ticks": 2880, "duration_ticks": 480, "pitch": 67, "lyric": "呀", "velocity": 90},
        ]:
            response = httpx.post(f"{base}/api/projects/{project['id']}/tracks/{track['id']}/notes", json=payload, headers=loopback_auth_headers())
            assert response.status_code == 200, response.text
        state = httpx.get(f"{base}/api/projects/{project['id']}", headers=loopback_auth_headers()).json()
        track_state = state["tracks"][0]
        first = track_state["vocal_clips"][0]
        breath_start_ticks = int(first["start_ticks"]) + int(first["duration_ticks"])
        track_state["reference_voice_path"] = str(reference_path)
        track_state["breaths"] = [{"start_ticks": breath_start_ticks, "duration_ticks": 240, "intensity": 0.9, "timbre": "natural"}]
        response = httpx.put(f"{base}/api/projects/{project['id']}", json=state, headers=loopback_auth_headers())
        assert response.status_code == 200, response.text
        job = httpx.post(f"{base}/api/projects/{project['id']}/render/vocal", json={"track_id": track["id"]}, headers=loopback_auth_headers()).json()
        final = wait_job(base, job["id"])
        assert final["status"] == "completed", final
        state = httpx.get(f"{base}/api/projects/{project['id']}", headers=loopback_auth_headers()).json()
        track_state = state["tracks"][0]
        mix_response = httpx.post(f"{base}/api/projects/{project['id']}/tracks/{track['id']}/independent-vocal-mix", headers=loopback_auth_headers())
        assert mix_response.status_code == 200, mix_response.text
        mix_path = mix_response.json()["path"]
        assert "vocal_independent_mixes" in mix_path
        assert Path(mix_path).exists()
        silence_file(track_state["render_path"])

        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            page = browser.new_page(viewport={"width": 1320, "height": 860})
            errors = []
            failed_requests = []
            media_requests = []
            mix_api_requests = []
            page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
            page.on("request", lambda request: media_requests.append(request.url) if "/renders/" in request.url else None)
            page.on("request", lambda request: mix_api_requests.append(request.url) if request.method == "POST" and "/independent-vocal-mix" in request.url else None)
            page.on("requestfailed", lambda request: failed_requests.append(request.url) if "/api/events" not in request.url and "/renders/" not in request.url and "/rendered-f0" not in request.url else None)
            page.goto(base + "/?task340=gap-breath-playback", wait_until="networkidle")
            page.wait_for_selector(".play-button", timeout=5000)
            if page.locator(".mixer-panel").count() == 0:
                page.keyboard.press("m")
                page.wait_for_selector(".mixer-panel", timeout=3000)
            if page.locator(".loudness-values").count() == 0:
                page.locator(".loudness-toggle").click()
                page.wait_for_selector(".loudness-values", timeout=3000)
            page.locator(".play-button").click()
            page.wait_for_timeout(2400)
            loudness = page.locator(".loudness-values").inner_text()
            assert "max −∞" not in loudness and "max -120.0" not in loudness, loudness
            page.locator(".play-button").click()
            assert mix_api_requests, "playback did not materialize the independent vocal mix"
            assert any("/vocal_independent_mixes/" in url for url in media_requests), media_requests
            assert len([item for item in httpx.get(f"{base}/api/jobs", headers=loopback_auth_headers()).json() if item["mode"] == "svs_score"]) == 1
            ARTIFACTS.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(ARTIFACTS / "03_gap_breath_independent_mix_playback.png"), full_page=True)
            assert page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth") <= 1
            assert errors == []
            assert failed_requests == []
            browser.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=5)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait(timeout=5)
