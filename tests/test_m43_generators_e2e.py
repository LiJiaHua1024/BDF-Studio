import os
import subprocess
import sys
import time
from pathlib import Path

import httpx
import numpy as np
import pytest
import soundfile as sf

from bdf_studio.core.models import AudioClip, Project, Track, TrackType
from bdf_studio.core.project_store import ProjectStore
from tests.browser_utils import default_browser_executable, loopback_auth_headers, open_studio_tab

ROOT = Path(__file__).resolve().parent.parent
PPQ = 480
SR = 48000


def wait_health(base: str):
    deadline = time.time() + 10
    while time.time() < deadline:
        try:
            if httpx.get(f"{base}/api/health", timeout=0.5, headers=loopback_auth_headers()).status_code == 200:
                return
        except Exception:
            time.sleep(0.1)
    raise RuntimeError("server did not start")


def wait_for(predicate, timeout=14, interval=0.15, message="condition timed out"):
    deadline = time.time() + timeout
    while time.time() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(interval)
    raise AssertionError(message)


def open_ai_section(page, title: str):
    """Open one of the AI workshop's accordion sections (only one is open at a time)."""
    open_studio_tab(page, "ai")
    page.locator(".ai-accordion-head", has_text=title).click()
    page.locator(".ai-accordion-card.is-open .ai-accordion-head", has_text=title).wait_for()


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_m43_sound_pool_speech_storyboard_library_browser(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    data = tmp_path / "data"
    source = tmp_path / "bed.wav"
    sf.write(str(source), (np.random.default_rng(3).standard_normal(SR * 4) * 0.15).astype(np.float32), SR)
    project = Project(title="M4.3 QA", ppq=480)
    bed = project.add_track(Track(name="Bed", type=TrackType.ACCOMPANIMENT))
    bed.clips.append(AudioClip(path=str(source), start_ticks=0, duration_ticks=project.seconds_to_ticks(4.0), label="Noise bed"))
    store = ProjectStore(data / "projects")
    store.save(project)

    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(data)
    env["BDF_STUDIO_PORT"] = "8847"
    env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = "http://127.0.0.1:8847"
    try:
        wait_health(base)
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            try:
                page = browser.new_page(viewport={"width": 1400, "height": 900})
                errors = []
                page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
                failed = []
                page.on("response", lambda response: failed.append(f"{response.status} {response.url}") if response.status >= 400 else None)
                page.goto(base + "/?qa=m43", wait_until="networkidle")
                page.wait_for_timeout(900)

                project_id = httpx.get(f"{base}/api/projects", headers=loopback_auth_headers()).json()[0]["id"]

                # ---------- Sound Generator: loop mode + duration preset + truthful weight copy ----------
                open_ai_section(page, "Sound Generator")
                page.locator(".sound-preset-chip", has_text="4 beats").first.click()
                page.locator(".sound-loop-checkbox").check()
                assert page.locator(".sound-weight-note").count() == 0  # Stage 4A removed engine disclaimers from the UI
                prompt = page.locator("textarea.sound-prompt-input")
                assert prompt.count() == 1, "sound prompt textarea must be present in the AI tab"
                prompt.fill("qa loop texture")
                # ---------- generate through the real HTTP surface for determinism ----------
                response = httpx.post(f"{base}/api/projects/{project_id}/render/sound-generate", json={
                    "caption": "qa loop texture",
                    "start_s": 0.0,
                    "end_s": 1.2,
                    "arrangement_start_ticks": 0,
                    "sound_loop_ready": True,
                    "sound_loop_crossfade_ms": 250.0,
                }, timeout=10, headers=loopback_auth_headers())
                assert response.status_code == 200, response.text
                job = response.json()
                wait_for(lambda: httpx.get(f"{base}/api/jobs", headers=loopback_auth_headers()).json() and any(j["id"] == job["id"] and j["status"] == "completed" for j in httpx.get(f"{base}/api/jobs", headers=loopback_auth_headers()).json()), message="sound job never completed")
                pool = httpx.get(f"{base}/api/projects/{project_id}/sound-pool", headers=loopback_auth_headers()).json()["entries"]
                assert len(pool) == 1
                assert pool[0]["loop_ready"] is True and pool[0]["loop_beats"] == 3
                # pool row appears in the panel with audition/reuse controls; the pool lives in the Library tab
                open_studio_tab(page, "library")
                pool_row = page.locator(f'[data-testid="sound-pool-row-{pool[0]["id"]}"]')
                wait_for(lambda: pool_row.count() > 0, message="pool row never rendered")
                assert pool_row.locator(".sound-pool-place").count() == 1
                # reuse placement through the real atom at exact ticks
                place = httpx.post(f"{base}/api/projects/{project_id}/sound-pool/{pool[0]['id']}/place", json={"arrangement_start_ticks": 960}, timeout=10, headers=loopback_auth_headers())
                assert place.status_code == 200, place.text
                tracks = httpx.get(f"{base}/api/projects/{project_id}", headers=loopback_auth_headers()).json()["tracks"]
                placed = [clip for track in tracks for clip in track.get("clips", []) if clip["start_ticks"] == 960]
                assert placed, "reused pool clip must land at exact ticks without regeneration"

                # ---------- Speech Generator: storyboard rows round trip ----------
                rows = [
                    {"voice": "en_US-lessac-medium", "text": "First qa line.", "speed": 1.0, "pitch": 0.0, "pause_after_ms": 300.0},
                    {"voice": "zh_CN-huayan-medium", "text": "第二行。", "speed": 1.2, "pitch": 1.0, "pause_after_ms": 0.0},
                ]
                put = httpx.put(f"{base}/api/projects/{project_id}/speech/storyboard", json={"rows": rows}, timeout=10, headers=loopback_auth_headers())
                assert put.status_code == 200, put.text
                got = httpx.get(f"{base}/api/projects/{project_id}/speech/storyboard", headers=loopback_auth_headers()).json()
                assert len(got["rows"]) == 2 and got["rows"][0]["pause_after_ms"] == 300.0
                parsed = httpx.post(f"{base}/api/projects/{project_id}/speech/parse", json={"script": "@en_US-lessac-medium Hello. @zh_CN-huayan-medium 你好", "default_voice": "en_US-lessac-medium"}, timeout=10, headers=loopback_auth_headers())
                assert parsed.status_code == 200 and len(parsed.json()["rows"]) == 2
                speech = httpx.post(f"{base}/api/projects/{project_id}/render/speech-generate", json={
                    "caption": "",
                    "arrangement_start_ticks": 0,
                    "speech_rows": rows,
                }, timeout=10, headers=loopback_auth_headers())
                assert speech.status_code == 200, speech.text
                speech_job = speech.json()
                assert len(speech_job["speech_rows"]) == 2
                wait_for(lambda: any(j["id"] == speech_job["id"] and j["status"] == "completed" for j in httpx.get(f"{base}/api/jobs", headers=loopback_auth_headers()).json()), message="speech job never completed")
                # storyboard table visible in the panel; persistence restores rows across a real reload
                open_ai_section(page, "Speech & Narration")
                wait_for(lambda: page.locator('[data-testid="speech-storyboard"]').count() > 0, message="storyboard table never rendered")
                page.reload(wait_until="networkidle")
                page.wait_for_timeout(700)
                open_ai_section(page, "Speech & Narration")
                wait_for(lambda: page.locator(".speech-storyboard-row").count() >= 2, timeout=8, message="persisted rows never restored after reload")
                assert page.locator(".speech-storyboard-row").nth(0).locator(".speech-row-text").input_value() == "First qa line."
                # restored rows must enable generation without re-entry (mount-time publish)
                assert page.locator(".speech-generate-button").is_enabled()
                # validation is loud through the API
                bad = httpx.post(f"{base}/api/projects/{project_id}/render/speech-generate", json={
                    "caption": "",
                    "arrangement_start_ticks": 0,
                    "speech_rows": [{"voice": "en_US-lessac-medium", "text": "x", "speed": 1, "pitch": 0, "pause_after_ms": 99999}],
                }, timeout=10, headers=loopback_auth_headers())
                assert bad.status_code == 422

                # ---------- Creative Library: audio sample save/insert, exact ticks ----------
                clip_id = httpx.get(f"{base}/api/projects/{project_id}", headers=loopback_auth_headers()).json()["tracks"][1]["clips"][0]["id"]
                saved = httpx.post(f"{base}/api/projects/{project_id}/samples/audio", json={"clip_id": clip_id, "name": "qa slice", "start_ticks": 0, "end_ticks": 960}, timeout=10, headers=loopback_auth_headers())
                assert saved.status_code == 200, saved.text
                sample_id = saved.json()["id"]
                samples = httpx.get(f"{base}/api/samples?query=qa", headers=loopback_auth_headers()).json()
                assert any(item["id"] == sample_id for item in samples), "tag/name search must find the audio sample"
                media = httpx.get(f"{base}/api/samples/{sample_id}/media", timeout=10, headers=loopback_auth_headers())
                assert media.status_code == 200 and len(media.content) > 1000
                insert = httpx.post(f"{base}/api/projects/{project_id}/samples/{sample_id}/insert-audio", json={"start_ticks": 4800}, timeout=10, headers=loopback_auth_headers())
                assert insert.status_code == 200, insert.text
                inserted = insert.json()["clip"]
                assert inserted["start_ticks"] == 4800 and inserted["duration_ticks"] == 960
                # occupied-lane video rejection is loud
                video_saved = httpx.post(f"{base}/api/projects/{project_id}/samples/video", json={"name": "vid"}, timeout=10, headers=loopback_auth_headers())
                assert video_saved.status_code == 422, "empty video lane must reject loudly"
                # invalid rows validation through the storyboard PUT is non-mutating
                bad_put = httpx.put(f"{base}/api/projects/{project_id}/speech/storyboard", json={"rows": [{"voice": "en_US-lessac-medium", "text": "", "speed": 1, "pitch": 0, "pause_after_ms": 0}]}, timeout=10, headers=loopback_auth_headers())
                assert bad_put.status_code == 422
                assert len(httpx.get(f"{base}/api/projects/{project_id}/speech/storyboard", headers=loopback_auth_headers()).json()["rows"]) == 2, "rejected PUT must not mutate persisted rows"

                unexpected = [e for e in errors if "favicon" not in e]
                assert not unexpected, f"console errors: {unexpected[:3]}"
                assert not failed, f"failed responses: {failed[:3]}"
            finally:
                browser.close()
    finally:
        server.terminate()
        server.wait(timeout=8)
