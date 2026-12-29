import io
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
from bdf_studio.core.voice_library import VoiceLibrary
from tests.browser_utils import default_browser_executable, loopback_auth_headers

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


def wav_file(path: Path, freq=220.0):
    sr = 24000
    t = np.arange(sr * 3) / sr
    sf.write(path, 0.1 * np.sin(2 * np.pi * freq * t), sr, format="WAV", subtype="PCM_16")


def wait_project_condition(base: str, project_id: str, predicate, timeout=4.0):
    deadline = time.time() + timeout
    latest = httpx.get(f"{base}/api/projects/{project_id}", timeout=3, headers=loopback_auth_headers()).json()
    while time.time() < deadline:
        latest = httpx.get(f"{base}/api/projects/{project_id}", timeout=3, headers=loopback_auth_headers()).json()
        if predicate(latest):
            return latest
        time.sleep(0.08)
    return latest


def drag_voice_until_project_state(page, source, target, base: str, project_id: str, predicate, attempts=3, **drag_kwargs):
    """Perform a real browser drag, allowing recovery from dropped synthetic drag events.

    A correct voice mutation is still required from the persisted project; this helper only
    retries when Chromium/Playwright occasionally fails to deliver the HTML5 drag sequence
    under the loaded validation host.
    """
    latest = httpx.get(f"{base}/api/projects/{project_id}", timeout=3, headers=loopback_auth_headers()).json()
    for _attempt in range(attempts):
        source.drag_to(target, **drag_kwargs)
        latest = wait_project_condition(base, project_id, predicate, timeout=1.4)
        if predicate(latest):
            return latest
    return latest


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_voice_library_drag_create_replace_and_collision(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    project = Project(title="Voice Library Canvas")
    vocal = Track(name="Lead", type=TrackType.VOCAL)
    project.add_track(vocal)
    audio = Track(name="Reference", type=TrackType.AUDIO)
    audio.clips.append(AudioClip(path="missing.wav", start_ticks=0, duration_ticks=960, label="ref"))
    project.add_track(audio)
    store = ProjectStore(tmp_path / "data" / "projects")
    store.save(project)

    library = VoiceLibrary(tmp_path / "data" / "voices")
    source = tmp_path / "source.wav"
    wav_file(source)
    voice_a = library.create("Aria.wav", io.BytesIO(source.read_bytes()))
    wav_file(source, 330.0)
    voice_b = library.create("Bella.wav", io.BytesIO(source.read_bytes()))

    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(tmp_path / "data")
    env["BDF_STUDIO_PORT"] = "8821"
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = "http://127.0.0.1:8821"
    try:
        wait_health(base)
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            page = browser.new_page(viewport={"width": 1400, "height": 900})
            errors = []
            page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.goto(base, wait_until="networkidle")
            page.wait_for_selector(".track-list", timeout=8000)

            page.locator(".voice-library-toggle").click()
            page.wait_for_selector(".voice-library-card", timeout=5000)
            page.locator('[data-voice-tab="custom"]').click()
            assert "Aria" in page.locator(".voice-library-popover").text_content()
            assert "Likes and Recent track local usage after assignment" in page.locator(".voice-library-popover").text_content()

            # Search, truthful metadata filters, likes, and info operate on the real local library.
            page.locator('[aria-label="Search voices"]').fill("Aria")
            popover_text = page.locator(".voice-library-popover").text_content() or ""
            assert "Aria" in popover_text and "Bella" not in popover_text and "Studio Vocal" not in popover_text
            page.locator('[aria-label="Search voices"]').fill("")
            page.locator('[aria-label="Voice language filter"]').select_option("en")
            assert "No voices match" in (page.locator(".voice-library-popover").text_content() or "")
            page.locator('[data-voice-tab="all"]').click()
            all_text = page.locator(".voice-library-popover").text_content() or ""
            assert "Studio Vocal · Female" in all_text and "Studio Vocal · Male" in all_text
            page.locator('[aria-label="Voice language filter"]').select_option("all")
            page.locator('[aria-label="Voice quality filter"]').select_option("clean")
            assert "Aria" in (page.locator(".voice-library-popover").text_content() or "")
            page.locator('[aria-label="Voice quality filter"]').select_option("warnings")
            assert "No voices match" in (page.locator(".voice-library-popover").text_content() or "")
            page.locator('[aria-label="Voice quality filter"]').select_option("all")
            page.locator('[aria-label="Show info for Aria"]').click()
            assert "Custom zero-shot" in (page.locator(".voice-library-popover").text_content() or "")
            assert "No measured quality warnings" in (page.locator(".voice-library-popover").text_content() or "")
            page.locator('[aria-label="Like Aria"]').click()
            page.wait_for_timeout(250)
            page.locator('[data-voice-tab="likes"]').click()
            likes_text = page.locator(".voice-library-popover").text_content() or ""
            assert "Aria" in likes_text and "Bella" not in likes_text
            page.locator('[data-voice-tab="custom"]').click()

            canvas = page.locator(".arrangement-content canvas")
            voice_card = page.locator(".voice-library-card", has_text="Aria").first
            saved = drag_voice_until_project_state(
                page, voice_card, canvas, base, project.id,
                lambda payload: len(payload["tracks"]) == 3,
                target_position={"x": 556, "y": 152},
            )
            assert len(saved["tracks"]) == 3
            created = saved["tracks"][-1]
            assert created["type"] == "vocal"
            assert created["name"] == "Aria"
            assert created["voice_id"] == voice_a.id
            assert created["reference_voice_path"] == voice_a.path
            assert len(created["vocal_clips"]) == 1
            assert created["vocal_clips"][0]["duration_ticks"] == 1920

            voice_b_card = page.locator(".voice-library-card", has_text="Bella").first
            saved = drag_voice_until_project_state(
                page, voice_b_card, page.locator(f'[data-track-id="{vocal.id}"]'), base, project.id,
                lambda payload: payload["tracks"][0]["voice_id"] == voice_b.id,
            )
            lead = saved["tracks"][0]
            assert lead["voice_id"] == voice_b.id
            assert lead["reference_voice_path"] == voice_b.path
            assert not lead["vocal_clips"]

            # Dropping onto a vocal lane both loads the voice and creates a real durable clip.
            saved = drag_voice_until_project_state(
                page, voice_b_card, canvas, base, project.id,
                lambda payload: len(payload["tracks"][0]["vocal_clips"]) == 1,
                target_position={"x": 336, "y": 42},
            )
            lead = saved["tracks"][0]
            assert len(lead["vocal_clips"]) == 1
            lane_clip = lead["vocal_clips"][0]
            assert lane_clip["start_ticks"] == 1440
            assert lane_clip["duration_ticks"] == 1920

            # Collision and typed non-vocal lanes are loud no-ops rather than hidden partial mutations.
            before = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
            voice_b_card.drag_to(canvas, target_position={"x": 336, "y": 42})
            page.wait_for_timeout(400)
            assert "overlap" in (page.locator(".clip-tool-error").text_content() or "")
            voice_b_card.drag_to(canvas, target_position={"x": 336, "y": 110})
            page.wait_for_timeout(400)
            assert "typed audio/MIDI lanes" in (page.locator(".clip-tool-error").text_content() or "")
            assert httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()["tracks"] == before["tracks"]

            # Click-to-place uses the same truthful placement engine: armed voice + vocal-lane click
            # creates an exact non-overlapping clip and disarms after success.
            page.locator(".voice-library-card", has_text="Aria").first.click()
            page.wait_for_selector(".voice-placement-hint", timeout=3000)
            assert "Click a vocal lane or empty canvas" in (page.locator(".voice-placement-hint").text_content() or "")
            canvas.click(position={"x": 836, "y": 42})
            page.wait_for_selector(".voice-placement-hint", state="detached", timeout=4000)
            saved = wait_project_condition(base, project.id, lambda payload: len(payload["tracks"][0]["vocal_clips"]) == 2)
            lead = saved["tracks"][0]
            assert len(lead["vocal_clips"]) == 2
            clicked_clip = sorted(lead["vocal_clips"], key=lambda clip: clip["start_ticks"])[-1]
            assert clicked_clip["start_ticks"] == 3600
            assert clicked_clip["duration_ticks"] == 1920

            # Invalid typed-lane click is loud and keeps placement armed; Escape cancels without mutation.
            before = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
            page.locator(".voice-library-card", has_text="Bella").first.click()
            canvas.click(position={"x": 556, "y": 110})
            page.wait_for_timeout(300)
            assert "typed audio/MIDI lanes" in (page.locator(".clip-tool-error").text_content() or "")
            assert page.locator(".voice-placement-hint").count() == 1
            page.keyboard.press("Escape")
            page.wait_for_timeout(200)
            assert page.locator(".voice-placement-hint").count() == 0
            assert httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()["tracks"] == before["tracks"]

            # The vocal track-panel voice affordance reopens the library; clicking empty canvas creates a track.
            page.locator(".voice-library-head button").click()
            page.locator(f'[data-track-id="{vocal.id}"] .track-voice-entry').click()
            page.wait_for_selector(".voice-library-card", timeout=3000)
            page.locator(".voice-library-card", has_text="Bella").first.click()
            page.locator(".arrangement-view").evaluate("el => { el.scrollTop = el.scrollHeight }")
            page.wait_for_timeout(100)
            canvas.click(position={"x": 756, "y": 213})
            saved = wait_project_condition(base, project.id, lambda payload: len(payload["tracks"]) == 4)
            assert len(saved["tracks"]) == 4
            clicked_track = saved["tracks"][-1]
            assert clicked_track["type"] == "vocal"
            assert clicked_track["name"] == "Bella"
            assert clicked_track["voice_id"] == voice_b.id
            assert clicked_track["vocal_clips"][0]["start_ticks"] == 3240
            assert clicked_track["vocal_clips"][0]["duration_ticks"] == 1920

            artifact_dir = ROOT / "artifacts" / "e2e_screenshots" / "voice_library_canvas_qa"
            artifact_dir.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(artifact_dir / "01_voice_library_canvas.png"), full_page=True)
            page.set_viewport_size({"width": 1100, "height": 760})
            page.wait_for_timeout(300)
            overflow = page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth")
            assert overflow == 0
            page.screenshot(path=str(artifact_dir / "02_voice_library_narrow.png"), full_page=True)
            page.set_viewport_size({"width": 1400, "height": 900})
            page.reload(wait_until="networkidle")
            page.wait_for_timeout(700)
            saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
            assert saved["tracks"][-1]["voice_id"] == voice_b.id
            assert len(saved["tracks"][0]["vocal_clips"]) == 2

            # Recent order is recorded only for successful placements/replacements and persists across reload.
            page.locator(".voice-library-toggle").click()
            page.locator('[data-voice-tab="recent"]').click()
            page.wait_for_timeout(300)
            recent_names = page.locator(".voice-library-card b").all_text_contents()
            assert recent_names[:2] == ["Bella", "Aria"]
            assert "Likes and Recent track local usage after assignment" in (page.locator(".voice-library-popover").text_content() or "")
            page.locator('[data-voice-tab="likes"]').click()
            assert "Aria" in (page.locator(".voice-library-popover").text_content() or "")
            assert not errors, errors[:4]
            browser.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=5)
        except subprocess.TimeoutExpired:
            server.kill()
