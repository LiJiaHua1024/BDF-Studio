import json
import math
import os
import struct
import subprocess
import sys
import time
import wave
from pathlib import Path

import httpx
import pytest

from bdf_studio.core.models import (
    AudioClip,
    Breath,
    EnvelopePoint,
    Note,
    Project,
    Track,
    TrackType,
    VocalClip,
    ensure_track_vocal_clip_integrity,
)
from bdf_studio.core.project_store import ProjectStore
from tests.browser_utils import default_browser_executable, loopback_auth_headers, open_studio_tab

ROOT = Path(__file__).resolve().parent.parent
ARTIFACTS = ROOT / "artifacts" / "e2e_screenshots" / "sample_arrangement_library_qa"
PPQ = 480
PX_PER_BEAT = 112
LABEL_WIDTH = 0  # the arrangement canvas has no label gutter; the track rail is a separate element


def write_fixture_wav(path: Path) -> None:
    """Write a tiny explicit CI fixture waveform; this is never a production engine."""
    rate = 22050
    frames = bytearray()
    for index in range(rate // 5):
        value = int(1200 * math.sin(2 * math.pi * 220 * index / rate))
        frames.extend(struct.pack("<h", value))
    with wave.open(str(path), "wb") as output:
        output.setnchannels(1)
        output.setsampwidth(2)
        output.setframerate(rate)
        output.writeframes(bytes(frames))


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


def _close_studio_drawer(page) -> None:
    if page.locator(".studio-drawer-overlay").count() > 0:
        page.evaluate("document.activeElement && document.activeElement.blur()")
        page.keyboard.press("Escape")
        page.locator(".studio-drawer-overlay").wait_for(state="detached", timeout=3000)


def open_sample_save_form(page):
    """Open the Library tab with its collapsed "Save as sample" form expanded."""
    open_studio_tab(page, "library")
    if page.locator(".sample-save-drawer").count() == 0:
        page.locator(".sample-library-section .inspector-compact-toggle", has_text="Save as sample").click()
    page.locator(".sample-save-drawer").wait_for()


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_arrangement_range_sample_browser(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    data = tmp_path / "data"
    project = Project(title="Arrangement Sample QA", ppq=480)
    track = Track(name="Vocal Source", type=TrackType.VOCAL)
    clip = VocalClip(name="Range Hook", start_ticks=960, duration_ticks=960)
    clip.automation.dynamic.extend([EnvelopePoint(ticks=1200, value=0.4), EnvelopePoint(ticks=1600, value=0.8)])
    track.vocal_clips.append(clip)
    track.notes.extend([
        Note(start_ticks=960, duration_ticks=480, pitch=60, lyric="你", clip_id=clip.id),
        Note(start_ticks=1440, duration_ticks=480, pitch=62, lyric="好", clip_id=clip.id),
    ])
    track.breaths.append(Breath(start_ticks=1200, duration_ticks=120, intensity=1.1))
    ensure_track_vocal_clip_integrity(track, project.ppq)
    project.tracks.append(track)
    fixture_audio = data / "fixture-bed.wav"
    data.mkdir(parents=True, exist_ok=True)
    write_fixture_wav(fixture_audio)
    audio_track = Track(name="Audio Bed", type=TrackType.AUDIO)
    audio_track.clips.append(AudioClip(path=str(fixture_audio), start_ticks=960, duration_ticks=960, label="Audio bed"))
    project.tracks.append(audio_track)
    store = ProjectStore(data / "projects")
    store.save(project)

    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(data)
    env["BDF_STUDIO_PORT"] = "8851"
    env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = "http://127.0.0.1:8851"
    results = {"console_errors": []}
    try:
        wait_health(base)
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            page = browser.new_page(viewport={"width": 1400, "height": 900}, locale="en-US")
            errors = []
            page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
            page.on("dialog", lambda dialog: dialog.accept())
            page.goto(base + "/?qa=arrangement-sample", wait_until="networkidle")
            page.wait_for_timeout(900)
            box = page.locator(".arrangement-view canvas").bounding_box()
            assert box

            # Drag a real arrangement marquee across the middle of the vocal clip.
            page.mouse.move(box["x"] + x_for_tick(1200) + 2, box["y"] + 54)
            page.mouse.down()
            page.mouse.move(box["x"] + x_for_tick(1680), box["y"] + 30, steps=8)
            page.mouse.up()
            page.wait_for_timeout(350)
            page.screenshot(path=str(ARTIFACTS / "01_arrangement_range_selected.png"), full_page=True)

            open_sample_save_form(page)
            button = page.locator(".sample-save-range-button")
            button.scroll_into_view_if_needed()
            page.locator(".sample-name-input").fill("Browser Range Sample")
            page.locator(".sample-description-input").fill("middle of vocal clip")
            page.locator(".sample-tags-input").fill("range, browser")
            button.click()
            row = page.locator(".sample-row", has_text="Browser Range Sample")
            row.wait_for(timeout=5000)
            assert "vocal_arrangement" in row.inner_text()
            assert "2 notes" in row.inner_text()
            page.screenshot(path=str(ARTIFACTS / "02_arrangement_sample_saved.png"), full_page=True)

            # Move the playhead beyond the source clip, then insert through the real UI.
            _close_studio_drawer(page)
            page.mouse.click(box["x"] + x_for_tick(2400), box["y"] + 10)
            page.wait_for_timeout(250)
            open_studio_tab(page, "library")
            row = page.locator(".sample-row", has_text="Browser Range Sample")
            row.wait_for(timeout=3000)
            row.locator(".sample-insert-button").click()
            deadline = time.time() + 3.0
            saved = None
            vocal = None
            pasted = None
            while time.time() < deadline:
                saved = httpx.get(f"{base}/api/projects/{project.id}", timeout=3, headers=loopback_auth_headers()).json()
                vocal = next(item for item in saved["tracks"] if item["id"] == track.id)
                pasted = next((item for item in vocal["vocal_clips"] if item["start_ticks"] == 2400), None)
                if pasted is not None:
                    break
                page.wait_for_timeout(100)
            assert pasted is not None
            assert pasted["duration_ticks"] == 480
            assert [(point["ticks"], point["value"]) for point in pasted["automation"]["dynamic"]] == [(2400, 0.4), (2800, 0.8), (2880, 0.8)]
            pasted_notes = [note for note in vocal["notes"] if note.get("clip_id") == pasted["id"]]
            assert [(note["start_ticks"], note["duration_ticks"], note["lyric"]) for note in pasted_notes] == [(2400, 240, "-"), (2640, 240, "好")]
            assert any(breath["start_ticks"] == 2400 and breath["intensity"] == pytest.approx(1.1) for breath in vocal["breaths"])
            page.screenshot(path=str(ARTIFACTS / "03_arrangement_sample_inserted.png"), full_page=True)

            # Mixed score+audio and audio-only marquee selections must reject loudly,
            # never silently drop the non-score lane.
            _close_studio_drawer(page)
            box = page.locator(".arrangement-view canvas").bounding_box()
            assert box
            page.mouse.move(box["x"] + x_for_tick(0) + 2, box["y"] + 50)
            page.mouse.down()
            page.mouse.move(box["x"] + x_for_tick(1680), box["y"] + 110, steps=8)
            page.mouse.up()
            page.wait_for_timeout(250)
            open_sample_save_form(page)
            page.locator(".sample-save-range-button").click()
            page.locator(".sample-message", has_text="multi-track/audio/video capture is not flattened").wait_for(timeout=3000)
            page.screenshot(path=str(ARTIFACTS / "04_mixed_audio_selection_rejected.png"), full_page=True)

            _close_studio_drawer(page)
            box = page.locator(".arrangement-view canvas").bounding_box()
            assert box
            page.mouse.move(box["x"] + x_for_tick(0) + 2, box["y"] + 106)
            page.mouse.down()
            page.mouse.move(box["x"] + x_for_tick(1680), box["y"] + 120, steps=5)
            page.mouse.up()
            page.wait_for_timeout(250)
            open_sample_save_form(page)
            page.locator(".sample-save-range-button").click()
            page.locator(".sample-message", has_text="audio/video content is unsupported").wait_for(timeout=3000)
            page.screenshot(path=str(ARTIFACTS / "05_audio_only_selection_rejected.png"), full_page=True)

            row = page.locator(".sample-row", has_text="Browser Range Sample")
            row.locator(".sample-delete-button").click()
            page.get_by_test_id("daw-dialog-confirm").click()
            page.wait_for_timeout(500)
            assert httpx.get(f"{base}/api/samples", timeout=3, headers=loopback_auth_headers()).json() == []
            persisted = httpx.get(f"{base}/api/projects/{project.id}", timeout=3, headers=loopback_auth_headers()).json()
            persisted_vocal = next(item for item in persisted["tracks"] if item["id"] == track.id)
            assert any(item["start_ticks"] == 2400 for item in persisted_vocal["vocal_clips"])
            page.reload(wait_until="networkidle")
            page.wait_for_timeout(700)
            open_studio_tab(page, "library")
            assert page.locator("text=Bounded capture requires one score track").count() == 0
            overflow = page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth")
            assert overflow <= 1
            page.screenshot(path=str(ARTIFACTS / "06_arrangement_sample_deleted_insert_persists.png"), full_page=True)
            results.update({"pasted_clip_id": pasted["id"]})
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
