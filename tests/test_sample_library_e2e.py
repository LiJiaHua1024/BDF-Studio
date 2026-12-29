import json
import os
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from bdf_studio.core.models import (
    Breath,
    EnvelopePoint,
    MidiClip,
    MidiControlPoint,
    MidiNote,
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
ARTIFACTS = ROOT / "artifacts" / "e2e_screenshots" / "sample_library_qa"
PPQ = 480
PX_PER_BEAT = 112
LABEL_WIDTH = 0  # the arrangement canvas has no label gutter; the track rail is a separate element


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


def open_sample_save_form(page):
    """Open the Library tab with its collapsed "Save as sample" form expanded."""
    open_studio_tab(page, "library")
    if page.locator(".sample-save-drawer").count() == 0:
        page.locator(".sample-library-section .inspector-compact-toggle", has_text="Save as sample").click()
    page.locator(".sample-save-drawer").wait_for()


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_local_sample_library_browser(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    data = tmp_path / "data"
    project = Project(title="Sample Browser QA", ppq=480)
    midi_track = Track(name="MIDI Source", type=TrackType.MIDI)
    midi_clip = MidiClip(
        name="Browser Riff",
        start_ticks=480,
        duration_ticks=960,
        notes=[MidiNote(start_ticks=0, duration_ticks=240, pitch=60), MidiNote(start_ticks=240, duration_ticks=240, pitch=64)],
        controller_curves={"cc1": [MidiControlPoint(tick=0, value=20), MidiControlPoint(tick=240, value=90)]},
    )
    midi_track.midi_clips.append(midi_clip)
    vocal_track = Track(name="Vocal Source", type=TrackType.VOCAL)
    vocal_clip = VocalClip(name="Browser Hook", start_ticks=960, duration_ticks=960)
    vocal_clip.automation.dynamic.append(EnvelopePoint(ticks=960, value=0.7))
    vocal_track.vocal_clips.append(vocal_clip)
    vocal_track.notes.extend([
        Note(start_ticks=960, duration_ticks=480, pitch=60, lyric="你", clip_id=vocal_clip.id),
        Note(start_ticks=1440, duration_ticks=480, pitch=62, lyric="好", clip_id=vocal_clip.id),
    ])
    vocal_track.breaths.append(Breath(start_ticks=1200, duration_ticks=120, intensity=1.2))
    ensure_track_vocal_clip_integrity(vocal_track, project.ppq)
    project.tracks.extend([midi_track, vocal_track])
    store = ProjectStore(data / "projects")
    store.save(project)

    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(data)
    env["BDF_STUDIO_PORT"] = "8850"
    env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = "http://127.0.0.1:8850"
    results = {"console_errors": []}
    try:
        wait_health(base)
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            page = browser.new_page(viewport={"width": 1400, "height": 900}, locale="en-US")
            errors = []
            page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
            page.on("dialog", lambda dialog: dialog.accept())
            page.goto(base + "/?qa=sample-library", wait_until="networkidle")
            page.wait_for_timeout(900)
            box = page.locator(".arrangement-view canvas").bounding_box()
            assert box
            page.mouse.click(box["x"] + x_for_tick(1920), box["y"] + 10)
            page.wait_for_timeout(250)

            open_sample_save_form(page)
            source = page.locator(".sample-source-select")
            source.scroll_into_view_if_needed()
            assert "Browser Riff" in source.inner_text()
            page.locator(".sample-name-input").fill("Browser MIDI Sample")
            page.locator(".sample-description-input").fill("local editable MIDI")
            page.locator(".sample-tags-input").fill("browser, midi")
            page.locator(".sample-save-button").click()
            row = page.locator(".sample-row", has_text="Browser MIDI Sample")
            row.wait_for(timeout=5000)
            assert "2 notes" in row.inner_text()
            assert "midi" in row.inner_text()
            page.screenshot(path=str(ARTIFACTS / "01_midi_sample_saved.png"), full_page=True)

            row.locator(".sample-insert-button").click()
            page.wait_for_timeout(700)
            saved = httpx.get(f"{base}/api/projects/{project.id}", timeout=3, headers=loopback_auth_headers()).json()
            midi_saved = next(track for track in saved["tracks"] if track["id"] == midi_track.id)
            inserted = next(clip for clip in midi_saved["midi_clips"] if clip["start_ticks"] == 1920)
            assert inserted["id"] != midi_clip.id
            assert [(note["start_ticks"], note["pitch"]) for note in inserted["notes"]] == [(0, 60), (240, 64)]
            assert [point["value"] for point in inserted["controller_curves"]["cc1"]] == [20, 90]
            page.screenshot(path=str(ARTIFACTS / "02_midi_sample_inserted.png"), full_page=True)

            undo = page.locator('[data-testid="undo-button"]')
            assert not undo.is_disabled()
            undo.click()
            deadline = time.time() + 5
            while time.time() < deadline:
                current = httpx.get(f"{base}/api/projects/{project.id}", timeout=3, headers=loopback_auth_headers()).json()
                current_midi = next(track for track in current["tracks"] if track["id"] == midi_track.id)
                if all(clip["start_ticks"] != 1920 for clip in current_midi["midi_clips"]):
                    break
                time.sleep(0.15)
            else:
                raise AssertionError("undo did not remove inserted MIDI sample")
            redo = page.locator('[data-testid="redo-button"]')
            assert not redo.is_disabled()
            redo.click()
            deadline = time.time() + 5
            while time.time() < deadline:
                current = httpx.get(f"{base}/api/projects/{project.id}", timeout=3, headers=loopback_auth_headers()).json()
                current_midi = next(track for track in current["tracks"] if track["id"] == midi_track.id)
                if any(clip["start_ticks"] == 1920 for clip in current_midi["midi_clips"]):
                    break
                time.sleep(0.15)
            else:
                raise AssertionError("redo did not restore inserted MIDI sample")

            page.locator(f'[data-track-id="{vocal_track.id}"] .track-name').click()
            page.wait_for_timeout(300)
            source = page.locator(".sample-source-select")
            assert "Browser Hook" in source.inner_text()
            page.locator(".sample-name-input").fill("Browser Vocal Sample")
            page.locator(".sample-description-input").fill("lyrics phonemes control")
            page.locator(".sample-tags-input").fill("vocal")
            page.locator(".sample-save-button").click()
            vocal_row = page.locator(".sample-row", has_text="Browser Vocal Sample")
            vocal_row.wait_for(timeout=5000)
            assert "vocal" in vocal_row.inner_text()
            assert "2 notes" in vocal_row.inner_text()
            vocal_row.locator(".sample-insert-button").click()
            page.wait_for_timeout(700)
            saved = httpx.get(f"{base}/api/projects/{project.id}", timeout=3, headers=loopback_auth_headers()).json()
            vocal_saved = next(track for track in saved["tracks"] if track["id"] == vocal_track.id)
            pasted = next(clip for clip in vocal_saved["vocal_clips"] if clip["start_ticks"] == 1920)
            assert pasted["id"] != vocal_clip.id
            assert pasted["automation"]["dynamic"][0]["ticks"] == 1920
            pasted_notes = [note for note in vocal_saved["notes"] if note.get("clip_id") == pasted["id"]]
            assert [(note["start_ticks"], note["lyric"]) for note in pasted_notes] == [(1920, "你"), (2400, "好")]
            assert any(breath["start_ticks"] == 2160 and breath["intensity"] == pytest.approx(1.2) for breath in vocal_saved["breaths"])
            page.screenshot(path=str(ARTIFACTS / "03_vocal_sample_inserted.png"), full_page=True)

            for name in ("Browser MIDI Sample", "Browser Vocal Sample"):
                sample_row = page.locator(".sample-row", has_text=name)
                sample_row.locator(".sample-delete-button").click()
                page.get_by_test_id("daw-dialog-confirm").click()
                page.wait_for_timeout(400)
            assert httpx.get(f"{base}/api/samples", timeout=3, headers=loopback_auth_headers()).json() == []
            persisted = httpx.get(f"{base}/api/projects/{project.id}", timeout=3, headers=loopback_auth_headers()).json()
            assert any(clip["start_ticks"] == 1920 for track in persisted["tracks"] for clip in track.get("midi_clips", []))
            assert any(clip["start_ticks"] == 1920 for track in persisted["tracks"] for clip in track.get("vocal_clips", []))
            page.reload(wait_until="networkidle")
            page.wait_for_timeout(700)
            open_studio_tab(page, "library")
            assert page.locator("#inspector-library .panel-title", has_text="Sample clips").count() == 1
            overflow = page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth")
            assert overflow <= 1
            page.screenshot(path=str(ARTIFACTS / "04_samples_deleted_insertions_persist.png"), full_page=True)
            results.update({"midi_inserted": inserted["id"], "vocal_inserted": pasted["id"]})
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
