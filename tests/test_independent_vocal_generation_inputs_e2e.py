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
from tests.browser_utils import default_browser_executable, loopback_auth_headers, open_studio_tab

ROOT = Path(__file__).resolve().parent.parent
ARTIFACTS = ROOT / "artifacts" / "e2e_screenshots" / "independent_vocal_generation_qa"


def wait_health(base: str, timeout: float = 10.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            if httpx.get(f"{base}/api/health", timeout=0.5, headers=loopback_auth_headers()).status_code == 200:
                return
        except Exception:
            time.sleep(0.1)
    raise RuntimeError("test server did not become healthy")


def wait_job(base: str, job_id: str, timeout: float = 12.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        job = httpx.get(f"{base}/api/jobs/{job_id}", timeout=3.0, headers=loopback_auth_headers()).json()
        if job["status"] in {"completed", "failed", "canceled"}:
            return job
        time.sleep(0.12)
    raise AssertionError("job did not finish")


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_vocal2bgm_ui_uses_independent_clips_after_disable_without_rerender(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(tmp_path / "data")
    env["BDF_STUDIO_PORT"] = "8881"
    env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = "http://127.0.0.1:8881"
    try:
        wait_health(base)
        rng = np.random.default_rng(339)
        reference_noise = np.zeros(48000 * 2, dtype=np.float32)
        for burst_start in (12000, 24000, 36000):
            reference_noise[burst_start:burst_start + 2400] += (rng.standard_normal(2400) * 0.05).astype(np.float32)
        reference_path = tmp_path / "gap-breath-reference.wav"
        sf.write(str(reference_path), reference_noise, 48000, subtype="PCM_24")
        project = httpx.post(f"{base}/api/projects", json={"title": "Independent Vocal2BGM QA"}, headers=loopback_auth_headers()).json()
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
        track_state["reference_voice_path"] = str(reference_path)
        breath_start_ticks = int(first["start_ticks"]) + int(first["duration_ticks"])
        track_state["breaths"] = [{"start_ticks": breath_start_ticks, "duration_ticks": 240, "intensity": 0.9, "timbre": "natural"}]
        response = httpx.put(f"{base}/api/projects/{project['id']}", json=state, headers=loopback_auth_headers())
        assert response.status_code == 200, response.text
        render_job = httpx.post(f"{base}/api/projects/{project['id']}/render/vocal", json={"track_id": track["id"]}, headers=loopback_auth_headers()).json()
        assert wait_job(base, render_job["id"])["status"] == "completed"
        state = httpx.get(f"{base}/api/projects/{project['id']}", headers=loopback_auth_headers()).json()
        track_state = state["tracks"][0]
        second = track_state["vocal_clips"][1]
        track_state["breaths"][0]["intensity"] = 0.25
        response = httpx.put(f"{base}/api/projects/{project['id']}", json=state, headers=loopback_auth_headers())
        assert response.status_code == 200, response.text
        response = httpx.post(f"{base}/api/projects/{project['id']}/tracks/{track['id']}/vocal-clips/{second['id']}/disabled", json={"disabled": True}, headers=loopback_auth_headers())
        assert response.status_code == 200, response.text
        assembled, assembled_sr = read_audio(Path(track_state["render_path"]))
        breath_start_seconds = breath_start_ticks / float(state["ppq"]) * 0.5
        breath_end_seconds = breath_start_seconds + 240 / float(state["ppq"]) * 0.5
        assembled_overlay_rms = float(np.sqrt(np.mean(np.square(assembled[int((breath_start_seconds + 0.01) * assembled_sr):int((breath_end_seconds - 0.015) * assembled_sr)]))))
        assert assembled_overlay_rms > 1e-5
        sf.write(track_state["render_path"], np.zeros_like(assembled), assembled_sr, subtype="PCM_24")

        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            page = browser.new_page(viewport={"width": 1320, "height": 860})
            errors = []
            failed_requests = []
            page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
            page.on("requestfailed", lambda request: failed_requests.append(request.url) if "/api/events" not in request.url and "/renders/" not in request.url else None)
            page.goto(base + "/?task325=independent-bgm", wait_until="networkidle")
            open_studio_tab(page, "voice")
            # The assembled render is stale (breath edited after rendering); the warning names the fresh
            # independent clip renders that generation inputs use instead.
            assert "playback uses updated clip renders" in page.locator(".stale-render-warning").inner_text(timeout=5000)
            open_studio_tab(page, "ai")
            button = page.get_by_role("button", name="Generate Accompaniment")
            button.wait_for(timeout=5000)
            # A stale render without a fresh independent mix would keep this button disabled.
            assert button.is_enabled()
            assert "Using selected vocal render" in page.locator(".ai-source-bar .path-readout").inner_text()
            before_jobs = httpx.get(f"{base}/api/jobs", headers=loopback_auth_headers()).json()
            button.click()
            deadline = time.time() + 25
            bgm_job = None
            while time.time() < deadline:
                jobs = httpx.get(f"{base}/api/jobs", headers=loopback_auth_headers()).json()
                bgm_job = next((job for job in jobs if job["mode"] == "vocal2bgm" and job["id"] not in {item["id"] for item in before_jobs}), None)
                if bgm_job and bgm_job["status"] in {"completed", "failed", "canceled"}:
                    break
                time.sleep(0.15)
            assert bgm_job is not None
            assert bgm_job["status"] == "completed", bgm_job
            assert "vocal_independent_mixes" in bgm_job.get("source_audio", "")
            mix_audio, mix_sr = read_audio(Path(bgm_job["source_audio"]))
            assert len(mix_audio) / mix_sr < 2.0
            mix_overlay_rms = float(np.sqrt(np.mean(np.square(mix_audio[int((breath_start_seconds + 0.01) * mix_sr):int((breath_end_seconds - 0.015) * mix_sr)]))))
            assert assembled_overlay_rms * 0.1 < mix_overlay_rms < assembled_overlay_rms * 0.6
            assert len([job for job in httpx.get(f"{base}/api/jobs", headers=loopback_auth_headers()).json() if job["mode"] == "svs_score"]) == 1
            ARTIFACTS.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(ARTIFACTS / "01_vocal2bgm_independent_source.png"), full_page=True)
            assert errors == []
            assert failed_requests == []
            browser.close()
    finally:
        server.terminate()
        server.wait(timeout=5)
