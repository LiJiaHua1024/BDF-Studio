import os
import subprocess
import sys
import time
from pathlib import Path

import httpx
import mido
import pytest

from bdf_studio.core.instruments import create_ai_instrument_track
from bdf_studio.core.midi_clips import create_midi_clip, create_midi_track, replace_midi_clip_notes
from bdf_studio.core.models import Project
from bdf_studio.core.project_store import ProjectStore
from tests.browser_utils import default_browser_executable, loopback_auth_headers

ROOT = Path(__file__).resolve().parent.parent
ARTIFACTS = ROOT / "artifacts/e2e_screenshots/midi_clip_clipboard_qa"


def wait_health(base: str):
    deadline = time.time() + 10
    while time.time() < deadline:
        try:
            if httpx.get(f"{base}/api/health", timeout=0.5, headers=loopback_auth_headers()).status_code == 200:
                return
        except Exception:
            time.sleep(0.1)
    raise RuntimeError("server did not start")


def _wait_until(page, predicate, timeout_ms: int = 3000):
    deadline = time.time() + timeout_ms / 1000.0
    last = None
    while time.time() < deadline:
        last = predicate()
        if last:
            return last
        page.wait_for_timeout(100)
    return last


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_midi_clip_clipboard_cross_type_and_import_placement_browser(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    data = tmp_path / "data"
    project = Project(title="MIDI Clipboard QA", ppq=480)
    midi_track = create_midi_track(project, "Keys")
    ai_track = create_ai_instrument_track(project, "violin", "Violin")
    clip = create_midi_clip(project, midi_track.id, 0, 960, "Riff")
    replace_midi_clip_notes(project, clip.id, [{"start_ticks": 0, "duration_ticks": 480, "pitch": 60, "velocity": 110}])
    store = ProjectStore(data / "projects")
    store.save(project)

    import_path = tmp_path / "import-place.mid"
    mid = mido.MidiFile(ticks_per_beat=480)
    source_track = mido.MidiTrack()
    source_track.append(mido.Message("note_on", note=67, velocity=96, time=0))
    source_track.append(mido.Message("note_off", note=67, velocity=0, time=480))
    mid.tracks.append(source_track)
    mid.save(import_path)

    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(data)
    env["BDF_STUDIO_PORT"] = "8815"
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = "http://127.0.0.1:8815"
    try:
        wait_health(base)
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            page = browser.new_page(viewport={"width": 1400, "height": 900})
            errors = []
            page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
            page.goto(base, wait_until="networkidle")
            # Malformed persisted clipboard data must be ignored defensively rather
            # than breaking arrangement startup. The valid copy below overwrites it.
            page.evaluate("""() => localStorage.setItem('bdf-studio-arrangement-clipboard-v1', JSON.stringify({
              version: 1,
              audio: [null],
              midi: [{ sourceTrackId: 'bad', sourceTrackType: 'midi', clip: {}, relativeStart: 0 }],
              vocalRange: [{ sourceTrackId: 'bad', notes: [], rangeRelativeStart: 0 }],
              vocalWhole: { sourceTrackId: 'bad', payload: { clip: { duration_ticks: 480 }, breaths: [{}] } },
            }))""")
            page.reload(wait_until="networkidle")
            page.wait_for_timeout(900)
            box = page.locator(".arrangement-view canvas").bounding_box()
            assert box
            page.mouse.click(box["x"] + 344, box["y"] + 41, button="right")
            paste_button = page.get_by_role("button", name="Paste copied part at cursor")
            assert paste_button.is_enabled()
            paste_button.click()
            page.wait_for_selector(".audio-tool-toast", timeout=3000)
            assert "copy an arrangement clip or selected part first" in page.locator(".audio-tool-toast").inner_text()
            saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
            assert len(next(item for item in saved["tracks"] if item["type"] == "midi")["midi_clips"]) == 1
            assert len(next(item for item in saved["tracks"] if item["type"] == "ai_instrument")["midi_clips"]) == 0
            page.keyboard.press("Escape")
            page.wait_for_timeout(150)

            # Moving the clip from the General MIDI row to the AI-instrument row is
            # ACE's documented type-conversion path and must preserve clip identity.
            page.mouse.move(box["x"] + 150, box["y"] + 34)
            page.mouse.down()
            page.mouse.move(box["x"] + 150, box["y"] + 95, steps=6)
            page.mouse.up()
            page.wait_for_timeout(600)
            saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
            midi_saved = next(item for item in saved["tracks"] if item["type"] == "midi")
            ai_saved = next(item for item in saved["tracks"] if item["type"] == "ai_instrument")
            assert len(midi_saved["midi_clips"]) == 0
            assert len(ai_saved["midi_clips"]) == 1
            assert ai_saved["midi_clips"][0]["id"] == clip.id
            assert ai_saved["midi_clips"][0]["start_ticks"] == 0
            ai_icon = page.locator(f'[data-track-id="{ai_track.id}"] .track-type-icon.type-ai_instrument')
            assert ai_icon.is_visible() and ai_icon.get_attribute("title") == "AI instrument track"
            page.keyboard.press("Control+z")
            page.wait_for_timeout(500)
            midi_icon = page.locator(f'[data-track-id="{midi_track.id}"] .track-type-icon.type-midi')
            assert midi_icon.is_visible() and midi_icon.get_attribute("title") == "MIDI track"
            page.keyboard.press("Control+y")
            page.wait_for_timeout(500)
            ai_icon = page.locator(f'[data-track-id="{ai_track.id}"] .track-type-icon.type-ai_instrument')
            assert ai_icon.is_visible() and ai_icon.get_attribute("title") == "AI instrument track"

            # Copy the converted AI-instrument clip and paste it back onto the MIDI lane.
            page.mouse.click(box["x"] + 150, box["y"] + 95, button="right")
            page.get_by_role("button", name="Copy MIDI clip").click()
            page.wait_for_timeout(120)
            stored = page.evaluate("() => JSON.parse(localStorage.getItem('bdf-studio-arrangement-clipboard-v1') || '{}')")
            assert stored["version"] == 1
            assert len(stored["midi"]) == 1
            assert stored["midi"][0]["clip"]["notes"][0]["pitch"] == 60

            # This is truthful browser-local clipboard persistence: reloading the
            # page clears React refs, but the copied arrangement part remains
            # pasteable from localStorage when system clipboard access is absent
            # or denied. BDF Studio does not claim guaranteed OS clipboard sync.
            page.reload(wait_until="networkidle")
            page.wait_for_selector(".arrangement-view canvas", timeout=5000)
            page.wait_for_timeout(700)
            box = page.locator(".arrangement-view canvas").bounding_box()
            assert box
            def midi_track_state():
                proj = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
                return next(item for item in proj["tracks"] if item["type"] == "midi")

            page.mouse.click(box["x"] + 344, box["y"] + 41, button="right")
            page.get_by_role("button", name="Paste copied part at cursor").click()
            _wait_until(page, lambda: len(midi_track_state()["midi_clips"]) == 1)
            midi_saved = midi_track_state()
            assert len(midi_saved["midi_clips"]) == 1
            assert midi_saved["midi_clips"][0]["start_ticks"] == 1200
            assert midi_saved["midi_clips"][0]["id"] != clip.id
            assert midi_saved["midi_clips"][0]["notes"][0]["pitch"] == 60

            # Duplicate the converted clip immediately after its end, then delete/undo the duplicate.
            page.mouse.click(box["x"] + 400, box["y"] + 41, button="right")
            page.get_by_role("button", name="Duplicate MIDI clip").click()
            _wait_until(page, lambda: len(midi_track_state()["midi_clips"]) == 2)
            midi_saved = midi_track_state()
            assert [item["start_ticks"] for item in midi_saved["midi_clips"]] == [1200, 2160]
            page.mouse.click(box["x"] + 580, box["y"] + 41, button="right")
            page.get_by_role("button", name="Delete MIDI clip").click()
            _wait_until(page, lambda: len(midi_track_state()["midi_clips"]) == 1)
            midi_saved = midi_track_state()
            assert len(midi_saved["midi_clips"]) == 1
            page.keyboard.press("Control+z")
            _wait_until(page, lambda: len(midi_track_state()["midi_clips"]) == 2)
            midi_saved = midi_track_state()
            assert len(midi_saved["midi_clips"]) == 2

            # Import a MIDI file as clip content at the first-row arrangement position.
            page.mouse.click(box["x"] + 800, box["y"] + 41, button="right")
            page.get_by_role("button", name="Import MIDI as clip here").click()
            page.set_input_files('input.midi-clip-import-input', str(import_path))
            _wait_until(
                page,
                lambda: any(any(note["pitch"] == 67 for note in item["notes"]) for item in midi_track_state()["midi_clips"]),
            )
            midi_saved = midi_track_state()
            imported = [item for item in midi_saved["midi_clips"] if any(note["pitch"] == 67 for note in item["notes"])]
            assert imported
            assert imported[0]["start_ticks"] > 2500

            assert page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth") == 0
            ARTIFACTS.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(ARTIFACTS / "01_midi_clip_clipboard_import.png"), full_page=True)
            assert not errors, errors
            browser.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=3)
        except subprocess.TimeoutExpired:
            server.kill()
