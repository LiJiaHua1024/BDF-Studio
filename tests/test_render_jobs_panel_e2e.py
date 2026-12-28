import os
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from tests.browser_utils import default_browser_executable, loopback_auth_headers, open_studio_tab

ROOT = Path(__file__).resolve().parent.parent


def wait_health(base: str):
    deadline = time.time() + 10
    while time.time() < deadline:
        try:
            if httpx.get(f"{base}/api/health", timeout=0.5, headers=loopback_auth_headers()).status_code == 200:
                return
        except Exception:
            time.sleep(0.1)
    raise RuntimeError("server did not start")


def wait_job_status(base: str, job_id: str, status: str):
    deadline = time.time() + 5
    while time.time() < deadline:
        job = httpx.get(f"{base}/api/jobs/{job_id}", timeout=2, headers=loopback_auth_headers()).json()
        if job["status"] == status:
            return job
        time.sleep(0.05)
    raise AssertionError(f"job {job_id} did not reach {status}")


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_jobs_panel_fifo_positions_follow_global_queue_order_browser(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(tmp_path / "data")
    env["BDF_STUDIO_PORT"] = "8899"
    env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
    env["BDF_STUDIO_CI_FIXTURE_DELAY_SECONDS"] = "2.5"
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = "http://127.0.0.1:8899"
    browser = None
    try:
        wait_health(base)
        project = httpx.post(f"{base}/api/projects", json={"title": "FIFO Jobs QA"}, headers=loopback_auth_headers()).json()
        track = project["tracks"][0]
        response = httpx.post(
            f"{base}/api/projects/{project['id']}/tracks/{track['id']}/notes",
            json={"start_ticks": 0, "duration_ticks": 480, "pitch": 60, "lyric": "你", "velocity": 90}, headers=loopback_auth_headers()
        )
        assert response.status_code == 200, response.text
        other = httpx.post(f"{base}/api/projects", json={"title": "FIFO Other Project"}, headers=loopback_auth_headers()).json()
        other_track = other["tracks"][0]
        response = httpx.post(
            f"{base}/api/projects/{other['id']}/tracks/{other_track['id']}/notes",
            json={"start_ticks": 0, "duration_ticks": 480, "pitch": 60, "lyric": "你", "velocity": 90}, headers=loopback_auth_headers()
        )
        assert response.status_code == 200, response.text

        jobs = []
        response = httpx.post(f"{base}/api/projects/{project['id']}/render/vocal", json={"track_id": track["id"]}, headers=loopback_auth_headers())
        assert response.status_code == 200, response.text
        jobs.append(response.json())
        response = httpx.post(f"{base}/api/projects/{other['id']}/render/vocal", json={"track_id": other_track["id"]}, headers=loopback_auth_headers())
        assert response.status_code == 200, response.text
        other_queued = response.json()
        for _ in range(2):
            response = httpx.post(f"{base}/api/projects/{project['id']}/render/vocal", json={"track_id": track["id"]}, headers=loopback_auth_headers())
            assert response.status_code == 200, response.text
            jobs.append(response.json())
        wait_job_status(base, jobs[0]["id"], "running")
        for queued in [other_queued, *jobs[1:]]:
            assert httpx.get(f"{base}/api/jobs/{queued['id']}", headers=loopback_auth_headers()).json()["status"] == "queued"

        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            page = browser.new_page(viewport={"width": 1400, "height": 900})
            project_id = project["id"]
            page.add_init_script(f"window.localStorage.setItem('bdf_studio_current_project_id', '{project_id}')")
            page.goto(base + "/?task324=fifo-jobs", wait_until="networkidle")
            page.wait_for_selector(".arrangement-view canvas", timeout=5000)
            drawer = open_studio_tab(page, "jobs")
            drawer.locator(".job-card").first.wait_for(timeout=5000)
            rows = page.evaluate(
                """() => [...document.querySelectorAll('.jobs-section .job-card')].map(card => ({
                  status: card.querySelector('.job-row span')?.textContent || '',
                  timing: card.querySelector('.job-timing')?.textContent || '',
                  text: card.textContent || ''
                }))"""
            )
            queued_rows = [row for row in rows if "queued" in row["status"].lower()]
            assert len(queued_rows) == 2
            first_created = min(jobs[1]["created_at"], jobs[2]["created_at"])
            # Cards remain newest-first. The other project's job is the true
            # global FIFO #1, so this project's older/newer queued jobs are #2/#3.
            newer_text = queued_rows[0]["timing"]
            older_text = queued_rows[1]["timing"]
            assert first_created == jobs[1]["created_at"]
            try:
                assert "FIFO #2" in older_text
                assert "FIFO #3" in newer_text
            finally:
                browser.close()
                browser = None
    finally:
        server.kill()
        server.wait(timeout=5)
