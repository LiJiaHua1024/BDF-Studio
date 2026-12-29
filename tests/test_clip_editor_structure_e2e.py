import os
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from bdf_studio.core.models import AudioClip, MidiClip, MidiNote, Note, Project, Track, TrackType
from bdf_studio.core.project_store import ProjectStore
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


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_clip_editor_hide_persist_and_doubleclick_reopen(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    project = Project(title="Clip Editor Structure")
    vocal = Track(name="Lead", type=TrackType.VOCAL)
    vocal.notes.append(Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="Hel"))
    project.add_track(vocal)
    midi = Track(name="Keys", type=TrackType.MIDI)
    midi.midi_clips.append(MidiClip(name="Keys clip", start_ticks=0, duration_ticks=960, notes=[MidiNote(start_ticks=0, duration_ticks=480, pitch=60)]))
    midi.midi_clips.append(MidiClip(name="Keys clip B", start_ticks=1920, duration_ticks=960, notes=[MidiNote(start_ticks=0, duration_ticks=480, pitch=64)]))
    project.add_track(midi)
    audio = Track(name="Reference Audio", type=TrackType.AUDIO)
    audio.clips.append(AudioClip(path="missing.wav", start_ticks=0, duration_ticks=960, label="ref-a"))
    audio.clips.append(AudioClip(path="missing.wav", start_ticks=1920, duration_ticks=960, label="ref-b"))
    project.add_track(audio)
    empty = Track(name="Empty Lane", type=TrackType.AUDIO)
    project.add_track(empty)
    store = ProjectStore(tmp_path / "data" / "projects")
    store.save(project)

    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(tmp_path / "data")
    env["BDF_STUDIO_PORT"] = "8817"
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = "http://127.0.0.1:8817"
    try:
        wait_health(base)
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            page = browser.new_page(viewport={"width": 1400, "height": 900})
            errors = []
            page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
            page.goto(base, wait_until="networkidle")
            page.wait_for_selector(".piano-roll-shell", timeout=8000)
            initial_height = page.locator(".arrangement-view").evaluate("el => el.getBoundingClientRect().height")
            assert initial_height <= 215

            # Overlapping vocal/MIDI/audio clips at the marker use the explicit
            # BDF Studio winner rule: selected-track hit first, otherwise topmost;
            # the ownership strip visibly cycles co-located candidates.
            page.evaluate("document.querySelector('.arrangement-view').scrollTop = 62")
            page.wait_for_timeout(80)
            arrangement = page.locator(".arrangement-content canvas")
            box = arrangement.bounding_box()
            assert box
            # Track labels now live in the track rail beside the canvas; clicking one selects the lane without seeking.
            page.locator(f'[data-track-id="{empty.id}"] .track-name').first.click()
            page.wait_for_timeout(350)
            owner = page.locator(".clip-editor-owner-hint")
            assert owner.count() == 1
            assert "Lead" in (owner.text_content() or "")
            assert "1/3" in (owner.text_content() or "")
            assert page.locator(".piano-roll-shell").count() == 1
            owner.click()
            page.wait_for_timeout(250)
            assert "Keys" in (owner.text_content() or "")
            assert "2/3" in (owner.text_content() or "")
            assert page.locator(".general-midi-editor").count() == 1
            owner.click()
            page.wait_for_timeout(250)
            assert page.locator(".general-midi-editor").count() == 0
            assert page.locator(".piano-roll-shell").count() == 0
            page.wait_for_selector(".audio-clip-editor", timeout=5000)
            assert "ref-a" in (page.locator(".audio-clip-editor-header").text_content() or "")
            page.locator('.audio-clip-editor-header button[aria-label="Close"]').click()
            page.wait_for_timeout(250)
            page.evaluate("document.querySelector('.arrangement-view').scrollTop = 0")
            page.wait_for_timeout(80)
            box = arrangement.bounding_box()
            assert box
            page.locator(f'[data-track-id="{vocal.id}"] .track-name').first.click()
            page.evaluate("document.activeElement instanceof HTMLElement && document.activeElement.blur()")
            page.wait_for_timeout(350)
            assert "Lead" in (owner.text_content() or "")
            assert "1/3" in (owner.text_content() or "")
            assert page.locator(".audio-clip-editor").count() == 0
            assert page.locator(".piano-roll-shell").count() == 1

            # ACE documents Shift+Tab as the clip-viewer open/collapse shortcut.
            page.keyboard.press("Shift+Tab")
            page.wait_for_timeout(350)
            assert page.locator(".piano-roll-shell").count() == 0
            page.keyboard.press("Shift+Tab")
            page.wait_for_selector(".piano-roll-shell", timeout=5000)

            page.locator(".editor-visibility-toggle").click()
            page.wait_for_timeout(350)
            assert page.locator(".piano-roll-shell").count() == 0
            hidden_height = page.locator(".arrangement-view").evaluate("el => el.getBoundingClientRect().height")
            assert hidden_height > initial_height + 250
            assert page.evaluate("localStorage.getItem('bdf_studio_clip_editor')") == "hidden"

            page.reload(wait_until="networkidle")
            page.wait_for_timeout(700)
            assert page.locator(".piano-roll-shell").count() == 0
            assert page.locator(".arrangement-view").evaluate("el => el.getBoundingClientRect().height") > initial_height + 250

            arrangement = page.locator(".arrangement-content canvas")
            box = arrangement.bounding_box()
            assert box
            # First lane vocal pseudo-clip: double-click reopens the documented Clip Editor.
            page.mouse.dblclick(box["x"] + 36, box["y"] + 24 + 31)
            page.wait_for_selector(".piano-roll-shell", timeout=5000)
            assert page.locator(".automation-panel").count() == 1

            page.locator(".editor-visibility-toggle").click()
            page.wait_for_timeout(350)
            assert page.locator(".piano-roll-shell").count() == 0
            box = arrangement.bounding_box()
            assert box
            # Second lane existing MIDI clip reopens the General MIDI editor rather than vocal automation.
            page.mouse.dblclick(box["x"] + 36, box["y"] + 24 + 62 + 31)
            page.wait_for_selector(".general-midi-editor", timeout=5000)
            assert page.locator(".automation-panel").count() == 0
            assert page.locator('input[aria-label="MIDI clip name"]').input_value() == "Keys clip"

            # The documented marker-line rule chooses the MIDI clip under the
            # marker when the user seeks, without switching merely because playback
            # time advances. Tick 1920 is x=448 at the default zoom.
            box = arrangement.bounding_box()
            assert box
            page.mouse.click(box["x"] + 448, box["y"] + 10)
            page.wait_for_timeout(350)
            assert page.locator('input[aria-label="MIDI clip name"]').input_value() == "Keys clip B"

            # An explicit double-click away from the marker wins until the user
            # seeks again; after that seek the marker-line rule takes over.
            page.mouse.dblclick(box["x"] + 36, box["y"] + 24 + 62 + 31)
            page.wait_for_timeout(350)
            assert page.locator('input[aria-label="MIDI clip name"]').input_value() == "Keys clip"
            page.mouse.click(box["x"] + 536, box["y"] + 10)
            page.wait_for_timeout(350)
            assert page.locator('input[aria-label="MIDI clip name"]').input_value() == "Keys clip B"

            # Audio tracks do not have a score editor. The bottom pane collapses
            # contextually instead of showing an empty vocal piano roll. When the
            # marker is on an audio clip, the toggle becomes a real Audio Editor
            # affordance and opens the existing truthful waveform editor.
            box = arrangement.bounding_box()
            assert box
            page.locator(f'[data-track-id="{audio.id}"] .track-name').first.click()
            page.wait_for_timeout(450)
            assert page.locator(".general-midi-editor").count() == 0
            assert page.locator(".piano-roll-shell").count() == 0
            assert page.locator(".automation-panel").count() == 0
            dock_toggle = page.locator('button[aria-label="Toggle Clip Editor"]')
            assert not dock_toggle.is_disabled()
            audio_height = page.locator(".arrangement-view").evaluate("el => el.getBoundingClientRect().height")
            assert audio_height > initial_height + 250
            dock_toggle.click()
            page.wait_for_selector(".audio-clip-editor", timeout=5000)
            assert "ref-b" in (page.locator(".audio-clip-editor-header").text_content() or "")

            # The audio editor is docked into the bottom Clip Editor layout rather
            # than floating over the arrangement: opening it reserves real flex
            # space, shrinks the arrangement, spans the center workspace, and
            # restores the arrangement when closed.
            docked_arrangement_height = page.locator(".arrangement-view").evaluate("el => el.getBoundingClientRect().height")
            assert audio_height - docked_arrangement_height > 180
            editor_box = page.locator(".audio-clip-editor").bounding_box()
            dock_box = page.locator(".audio-editor-dock").bounding_box()
            workspace_box = page.locator(".center-workspace").bounding_box()
            arrangement_box = page.locator(".arrangement-view").bounding_box()
            assert editor_box and dock_box and workspace_box and arrangement_box
            assert abs((editor_box["x"] - workspace_box["x"]) - 12) <= 3
            assert abs((workspace_box["width"] - editor_box["width"]) - 24) <= 3
            assert dock_box["height"] >= 320
            assert editor_box["y"] >= arrangement_box["y"] + arrangement_box["height"]
            artifact_dir = ROOT / "artifacts" / "e2e_screenshots" / "audio_editor_dock_qa"
            artifact_dir.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(artifact_dir / "01_audio_editor_docked.png"), full_page=True)

            # While the audio editor is open, seeking the static marker onto
            # another clip on the selected lane switches the edited clip.
            page.mouse.click(box["x"] + 6, box["y"] + 10)
            page.wait_for_timeout(350)
            assert "ref-a" in (page.locator(".audio-clip-editor-header").text_content() or "")
            # Double-clicking a different clip still opens that explicit clip even
            # when the marker is elsewhere; marker-line switching resumes only after
            # the user actually seeks again.
            page.mouse.dblclick(box["x"] + 448, box["y"] + 24 + 124 + 31)
            page.wait_for_timeout(350)
            assert "ref-b" in (page.locator(".audio-clip-editor-header").text_content() or "")
            page.mouse.click(box["x"] + 36, box["y"] + 10)
            page.wait_for_timeout(350)
            assert "ref-a" in (page.locator(".audio-clip-editor-header").text_content() or "")
            page.keyboard.press("Shift+Tab")
            page.wait_for_timeout(300)
            assert page.locator(".audio-clip-editor").count() == 0
            page.keyboard.press("Shift+Tab")
            page.wait_for_selector(".audio-clip-editor", timeout=5000)
            assert "ref-a" in (page.locator(".audio-clip-editor-header").text_content() or "")
            page.locator('.audio-clip-editor-header button[aria-label="Close"]').click()
            page.wait_for_timeout(300)
            assert page.locator(".audio-clip-editor").count() == 0
            restored_height = page.locator(".arrangement-view").evaluate("el => el.getBoundingClientRect().height")
            assert abs(restored_height - audio_height) < 4

            # ACE has one Clip Editor surface: explicitly opening a vocal clip
            # replaces the docked audio editor rather than stacking two editors.
            page.keyboard.press("Shift+Tab")
            page.wait_for_selector(".audio-clip-editor", timeout=5000)
            box = arrangement.bounding_box()
            assert box
            page.mouse.dblclick(box["x"] + 36, box["y"] + 24 + 31)
            page.wait_for_selector(".piano-roll-shell", timeout=5000)
            assert page.locator(".audio-clip-editor").count() == 0
            assert page.locator(".audio-editor-dock").evaluate("el => el.childElementCount") == 0

            # Returning to the vocal lane restores the user's still-visible editor state.
            page.locator(f'[data-track-id="{vocal.id}"] .track-name').first.click()
            page.wait_for_selector(".piano-roll-shell", timeout=5000)
            assert not page.locator(".editor-visibility-toggle").is_disabled()
            assert not errors, errors[:3]
            browser.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=5)
        except subprocess.TimeoutExpired:
            server.kill()
