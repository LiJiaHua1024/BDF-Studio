import json
import os
import subprocess
import sys
import time
from pathlib import Path

import httpx
import numpy as np
import pytest
import soundfile as sf

from bdf_studio.core.midi_clips import create_midi_track
from bdf_studio.core.models import AudioClip, MidiClip, MidiNote, Project, Track, TrackType
from bdf_studio.core.project_store import ProjectStore
from tests.browser_utils import default_browser_executable, loopback_auth_headers

ROOT = Path(__file__).resolve().parent.parent
ARTIFACTS = ROOT / "artifacts/e2e_screenshots/partial_range_arrangement_qa"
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


def wait_saved(base: str, project_id: str, predicate, timeout=4):
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        last = httpx.get(f"{base}/api/projects/{project_id}", headers=loopback_auth_headers()).json()
        if predicate(last):
            return last
        time.sleep(0.12)
    raise AssertionError(f"timed out waiting for saved project state: {last}")


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_partial_range_clip_selection_copy_split_delete_browser(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    data = tmp_path / "data"
    wav = tmp_path / "range-source.wav"
    sr = 22050
    t = np.arange(sr * 2) / sr
    sf.write(wav, (0.12 * np.sin(2 * np.pi * 220 * t)).astype(np.float32), sr)

    project = Project(title="Partial Range QA", ppq=PPQ)
    audio_track = Track(name="Audio", type=TrackType.AUDIO)
    project.tracks.append(audio_track)
    audio = AudioClip(path=str(wav), start_ticks=0, duration_ticks=1920, fade_in_ticks=120, fade_out_ticks=120, label="Take")
    audio_track.clips.append(audio)
    midi_track = create_midi_track(project, "Keys")
    midi = MidiClip(start_ticks=0, duration_ticks=1920, name="Riff")
    midi.notes = [
        MidiNote(start_ticks=0, duration_ticks=960, pitch=60, velocity=110),
        MidiNote(start_ticks=240, duration_ticks=960, pitch=64, velocity=100),
        MidiNote(start_ticks=960, duration_ticks=960, pitch=67, velocity=90),
    ]
    midi_track.midi_clips = [midi]
    store = ProjectStore(data / "projects")
    store.save(project)

    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(data)
    env["BDF_STUDIO_PORT"] = "8818"
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = "http://127.0.0.1:8818"
    try:
        wait_health(base)
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            context = browser.new_context(viewport={"width": 1400, "height": 900}, permissions=["clipboard-read", "clipboard-write"])
            page = context.new_page()
            errors = []
            page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
            page.goto(f"{base}/?qa=partial-range", wait_until="networkidle")
            page.wait_for_timeout(1000)
            box = page.locator(".arrangement-view canvas").bounding_box()
            assert box

            def drag_range():
                page.mouse.move(box["x"] + x_for_tick(240), box["y"] + 50)
                page.mouse.down()
                page.mouse.move(box["x"] + x_for_tick(960), box["y"] + 110, steps=8)
                page.mouse.up()
                page.wait_for_timeout(260)

            # A simple title-bar click creates a whole-clip selection, matching
            # ACE's documented clip-selection model.
            page.mouse.click(box["x"] + x_for_tick(480), box["y"] + 35)
            page.wait_for_timeout(180)
            page.mouse.click(box["x"] + x_for_tick(480), box["y"] + 35, button="right")
            assert page.get_by_role("button", name="Copy selected part").is_visible()
            page.mouse.click(box["x"] + x_for_tick(3000), box["y"] + 41)

            # Dragging through the clip body creates a persistent half-open musical
            # time-range selection over both the audio and MIDI rows.
            drag_range()
            ARTIFACTS.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(ARTIFACTS / "01_partial_range_selection.png"), full_page=True)

            # Splitting isolates the covered part into contiguous pieces without
            # moving or deleting anything.
            page.mouse.click(box["x"] + x_for_tick(480), box["y"] + 41, button="right")
            page.get_by_role("button", name="Split out selected part").click()
            wait_saved(base, project.id, lambda saved: len(next(t for t in saved["tracks"] if t["id"] == audio_track.id)["clips"]) == 3)
            saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
            audio_saved = next(t for t in saved["tracks"] if t["id"] == audio_track.id)
            midi_saved = next(t for t in saved["tracks"] if t["id"] == midi_track.id)
            assert [(item["start_ticks"], item["duration_ticks"]) for item in audio_saved["clips"]] == [(0, 240), (240, 720), (960, 960)]
            assert [(item["start_ticks"], item["duration_ticks"]) for item in midi_saved["midi_clips"]] == [(0, 240), (240, 720), (960, 960)]
            middle_midi = midi_saved["midi_clips"][1]
            assert len(middle_midi["notes"]) == 2
            assert sorted((note["start_ticks"], note["duration_ticks"], note["pitch"]) for note in middle_midi["notes"]) == [(0, 720, 60), (0, 720, 64)]
            page.mouse.click(box["x"] + x_for_tick(480), box["y"] + 41, button="right")
            assert not page.get_by_role("button", name="Split out selected part").is_visible()
            page.keyboard.press("Escape")

            page.keyboard.press("Control+z")
            wait_saved(base, project.id, lambda current: len(next(t for t in current["tracks"] if t["id"] == audio_track.id)["clips"]) == 1)

            # Dragging inside the persistent partial selection splits out exactly
            # that portion and moves it as one object. Undo restores the original
            # unsplit clips as one transaction.
            drag_range()
            page.mouse.move(box["x"] + x_for_tick(480), box["y"] + 35)
            page.mouse.down()
            page.mouse.move(box["x"] + x_for_tick(600), box["y"] + 35, steps=5)
            page.mouse.up()
            wait_saved(base, project.id, lambda current: any(item["start_ticks"] == 360 for item in next(t for t in current["tracks"] if t["id"] == audio_track.id)["clips"]))
            saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
            audio_saved = next(t for t in saved["tracks"] if t["id"] == audio_track.id)
            midi_saved = next(t for t in saved["tracks"] if t["id"] == midi_track.id)
            assert sorted((item["start_ticks"], item["duration_ticks"]) for item in audio_saved["clips"]) == [(0, 240), (360, 720), (960, 960)]
            assert sorted((item["start_ticks"], item["duration_ticks"]) for item in midi_saved["midi_clips"]) == [(0, 240), (360, 720), (960, 960)]
            moved_midi = next(item for item in midi_saved["midi_clips"] if item["start_ticks"] == 360)
            assert len(moved_midi["notes"]) == 2
            page.wait_for_function(
                """() => Number(document.querySelector('[data-testid="undo-button"]')?.getAttribute('data-undo-depth') || 0) >= 1""",
                timeout=4000,
            )
            page.keyboard.press("Control+z")
            wait_saved(base, project.id, lambda current: len(next(t for t in current["tracks"] if t["id"] == audio_track.id)["clips"]) == 1)

            # Re-select, copy only the covered part, and paste it later. Boundary
            # fades are not invented; only notes/audio inside the range are copied.
            drag_range()
            page.mouse.click(box["x"] + x_for_tick(480), box["y"] + 41, button="right")
            page.get_by_role("button", name="Copy selected part").click()
            deadline = time.time() + 3
            clipboard_text = ""
            while time.time() < deadline:
                try:
                    clipboard_text = page.evaluate("() => navigator.clipboard.readText()")
                    if "bdf-studio-arrangement-clipboard" in clipboard_text:
                        break
                except Exception:
                    pass
                time.sleep(0.1)
            assert "bdf-studio-arrangement-clipboard" in clipboard_text
            clipboard_payload = json.loads(clipboard_text)
            assert clipboard_payload["application"] == "bdf-studio" and clipboard_payload["version"] == 1
            assert len(clipboard_payload["audio"]) == 1 and len(clipboard_payload["midi"]) == 1

            # A corrupted BDF Studio payload is a loud no-op rather than a silent fallback or mutation.
            page.mouse.click(box["x"] + x_for_tick(2400), box["y"] + 41, button="right")
            page.evaluate("""() => navigator.clipboard.writeText(JSON.stringify({
              application: 'bdf-studio', kind: 'bdf-studio-arrangement-clipboard', version: 1,
              audio: 'corrupt', midi: [], vocalRange: [], vocalWhole: null
            }))""")
            page.get_by_role("button", name="Paste copied part at cursor").click()
            page.wait_for_selector(".clip-tool-error", timeout=3000)
            assert "invalid BDF Studio arrangement data" in page.locator(".clip-tool-error").inner_text()
            saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
            assert len(next(t for t in saved["tracks"] if t["id"] == audio_track.id)["clips"]) == 1
            assert len(next(t for t in saved["tracks"] if t["id"] == midi_track.id)["midi_clips"]) == 1

            # The valid system clipboard payload is read back and pasted atomically.
            page.evaluate("(text) => navigator.clipboard.writeText(text)", clipboard_text)
            page.get_by_role("button", name="Paste copied part at cursor").click()
            wait_saved(base, project.id, lambda current: len(next(t for t in current["tracks"] if t["id"] == audio_track.id)["clips"]) == 2 and len(next(t for t in current["tracks"] if t["id"] == midi_track.id)["midi_clips"]) == 2)
            saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
            audio_saved = next(t for t in saved["tracks"] if t["id"] == audio_track.id)
            midi_saved = next(t for t in saved["tracks"] if t["id"] == midi_track.id)
            pasted_audio = next(item for item in audio_saved["clips"] if item["start_ticks"] == 2400)
            assert pasted_audio["duration_ticks"] == 720
            assert pasted_audio["offset_ticks"] == 240
            assert pasted_audio["fade_in_ticks"] == 0 and pasted_audio["fade_out_ticks"] == 0
            pasted_midi = next(item for item in midi_saved["midi_clips"] if item["start_ticks"] == 2400)
            assert pasted_midi["duration_ticks"] == 720
            assert sorted((note["start_ticks"], note["duration_ticks"], note["pitch"]) for note in pasted_midi["notes"]) == [(0, 720, 60), (0, 720, 64)]

            # Duplicating clones the selected portions immediately after the selected
            # span as a bounded BDF Studio interpretation; undo removes both clones.
            page.mouse.click(box["x"] + x_for_tick(480), box["y"] + 41, button="right")
            page.get_by_role("button", name="Duplicate selected part").click()
            wait_saved(base, project.id, lambda current: len(next(t for t in current["tracks"] if t["id"] == audio_track.id)["clips"]) == 3)
            saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
            audio_saved = next(t for t in saved["tracks"] if t["id"] == audio_track.id)
            midi_saved = next(t for t in saved["tracks"] if t["id"] == midi_track.id)
            duplicated_audio = next(item for item in audio_saved["clips"] if item["start_ticks"] == 960 and item["duration_ticks"] == 720)
            duplicated_midi = next(item for item in midi_saved["midi_clips"] if item["start_ticks"] == 960 and item["duration_ticks"] == 720)
            assert duplicated_audio["offset_ticks"] == 240
            assert len(duplicated_midi["notes"]) == 2
            page.keyboard.press("Control+z")
            wait_saved(base, project.id, lambda current: len(next(t for t in current["tracks"] if t["id"] == audio_track.id)["clips"]) == 2)

            # Activate/Deactivate splits the selected part and toggles only that piece;
            # undo restores the unsplit original clips.
            drag_range()
            page.mouse.click(box["x"] + x_for_tick(480), box["y"] + 41, button="right")
            page.get_by_role("button", name="Activate/Deactivate selected part").click()
            wait_saved(base, project.id, lambda current: len(next(t for t in current["tracks"] if t["id"] == audio_track.id)["clips"]) == 4)
            saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
            audio_saved = next(t for t in saved["tracks"] if t["id"] == audio_track.id)
            midi_saved = next(t for t in saved["tracks"] if t["id"] == midi_track.id)
            assert next(item for item in audio_saved["clips"] if item["start_ticks"] == 240)["disabled"] is True
            assert next(item for item in midi_saved["midi_clips"] if item["start_ticks"] == 240)["disabled"] is True
            page.keyboard.press("Control+z")
            wait_saved(base, project.id, lambda current: len(next(t for t in current["tracks"] if t["id"] == audio_track.id)["clips"]) == 2)

            # Re-select the still-original clips before testing deletion.
            drag_range()

            # Delete removes only the selected portion of the original clips. The
            # pasted copies at 2400 are outside the original selection and survive.
            page.mouse.click(box["x"] + x_for_tick(480), box["y"] + 41, button="right")
            page.get_by_role("button", name="Delete selected part").click()
            wait_saved(base, project.id, lambda current: len(next(t for t in current["tracks"] if t["id"] == audio_track.id)["clips"]) == 3)
            saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
            audio_saved = next(t for t in saved["tracks"] if t["id"] == audio_track.id)
            midi_saved = next(t for t in saved["tracks"] if t["id"] == midi_track.id)
            original_audio = sorted((item["start_ticks"], item["duration_ticks"]) for item in audio_saved["clips"] if item["start_ticks"] < 2400)
            original_midi = sorted((item["start_ticks"], item["duration_ticks"]) for item in midi_saved["midi_clips"] if item["start_ticks"] < 2400)
            assert original_audio == [(0, 240), (960, 960)]
            assert original_midi == [(0, 240), (960, 960)]
            right_audio = next(item for item in audio_saved["clips"] if item["start_ticks"] == 960)
            assert right_audio["offset_ticks"] == 960
            assert right_audio["fade_in_ticks"] == 0
            right_midi = next(item for item in midi_saved["midi_clips"] if item["start_ticks"] == 960)
            assert all(note["start_ticks"] >= 0 for note in right_midi["notes"])

            page.keyboard.press("Control+z")
            wait_saved(base, project.id, lambda current: len(next(t for t in current["tracks"] if t["id"] == audio_track.id)["clips"]) == 2)
            page.keyboard.press("Control+y")
            wait_saved(base, project.id, lambda current: len(next(t for t in current["tracks"] if t["id"] == audio_track.id)["clips"]) == 3)

            page.reload(wait_until="networkidle")
            page.wait_for_timeout(650)
            saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
            assert len(next(t for t in saved["tracks"] if t["id"] == audio_track.id)["clips"]) == 3

            # A fresh valid external payload must remain pasteable after reload even
            # when browser-local/internal clipboard state is absent.
            external_payload = json.loads(clipboard_text)
            external_payload["midi"][0]["clip"]["notes"][0]["pitch"] = 61
            page.evaluate("(text) => navigator.clipboard.writeText(text)", json.dumps(external_payload))
            page.evaluate("() => localStorage.removeItem('bdf-studio-arrangement-clipboard-v1')")
            page.reload(wait_until="networkidle")
            page.wait_for_timeout(650)
            box = page.locator(".arrangement-view canvas").bounding_box()
            assert box
            page.mouse.click(box["x"] + x_for_tick(3200), box["y"] + 41, button="right")
            paste_button = page.get_by_role("button", name="Paste copied part at cursor")
            assert paste_button.is_enabled()
            paste_button.click()
            wait_saved(base, project.id, lambda current: len(next(t for t in current["tracks"] if t["id"] == audio_track.id)["clips"]) == 4 and len(next(t for t in current["tracks"] if t["id"] == midi_track.id)["midi_clips"]) == 4)
            saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
            midi_saved = next(t for t in saved["tracks"] if t["id"] == midi_track.id)
            fresh_paste = next(item for item in midi_saved["midi_clips"] if any(note["pitch"] == 61 for note in item["notes"]))
            assert fresh_paste["start_ticks"] >= 3120
            page.screenshot(path=str(ARTIFACTS / "02_partial_range_after_delete.png"), full_page=True)
            assert page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth") == 0
            assert not errors, errors
            browser.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=3)
        except subprocess.TimeoutExpired:
            server.kill()

@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_vertical_media_only_range_drag_move_browser(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    data = tmp_path / "data"
    project = Project(title="Vertical Media Range Move QA", ppq=PPQ)
    audio1 = Track(name="Audio 1", type=TrackType.AUDIO)
    audio1.clips = [AudioClip(path="missing.wav", start_ticks=0, duration_ticks=1920, label="Take")]
    midi1 = Track(name="Keys 1", type=TrackType.MIDI)
    midi = MidiClip(start_ticks=0, duration_ticks=1920, name="Riff")
    midi.notes = [MidiNote(start_ticks=240, duration_ticks=720, pitch=60, velocity=96)]
    midi1.midi_clips = [midi]
    audio2 = Track(name="Audio 2", type=TrackType.AUDIO)
    midi2 = Track(name="Keys 2", type=TrackType.MIDI)
    project.tracks.extend([audio1, midi1, audio2, midi2])
    store = ProjectStore(data / "projects")
    store.save(project)

    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(data)
    env["BDF_STUDIO_PORT"] = "8840"
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = "http://127.0.0.1:8840"
    artifacts = ROOT / "artifacts/e2e_screenshots/vertical_media_range_move_qa"
    try:
        wait_health(base)
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            page = browser.new_page(viewport={"width": 1400, "height": 900})
            errors = []
            page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
            page.goto(f"{base}/?qa=vertical-media-range-move", wait_until="networkidle")
            page.wait_for_timeout(900)
            box = page.locator(".arrangement-view canvas").bounding_box()
            assert box
            artifacts.mkdir(parents=True, exist_ok=True)

            def state(saved):
                return {
                    "audio1": sorted((c["start_ticks"], c["duration_ticks"]) for c in saved["tracks"][0]["clips"]),
                    "midi1": sorted((c["start_ticks"], c["duration_ticks"]) for c in saved["tracks"][1]["midi_clips"]),
                    "audio2": sorted((c["start_ticks"], c["duration_ticks"]) for c in saved["tracks"][2]["clips"]),
                    "midi2": sorted((c["start_ticks"], c["duration_ticks"]) for c in saved["tracks"][3]["midi_clips"]),
                }

            original = {"audio1": [(0, 1920)], "midi1": [(0, 1920)], "audio2": [], "midi2": []}
            moved = {"audio1": [(0, 240), (960, 960)], "midi1": [(0, 240), (960, 960)], "audio2": [(360, 720)], "midi2": [(360, 720)]}

            def select_range():
                page.mouse.move(box["x"] + x_for_tick(240), box["y"] + 50)
                page.mouse.down()
                page.mouse.move(box["x"] + x_for_tick(960), box["y"] + 110, steps=8)
                page.mouse.up()
                page.wait_for_timeout(260)

            select_range()
            start_x = box["x"] + x_for_tick(480)
            start_y = box["y"] + 35
            end_x = box["x"] + x_for_tick(600)
            end_y = start_y + 124
            page.mouse.move(start_x, start_y)
            page.mouse.down()
            page.mouse.move(end_x, end_y, steps=10)
            page.wait_for_timeout(180)
            page.screenshot(path=str(artifacts / "01_vertical_media_ghost.png"), full_page=True)
            page.mouse.up()
            wait_saved(base, project.id, lambda saved: state(saved) == moved)
            page.wait_for_timeout(250)
            page.screenshot(path=str(artifacts / "02_vertical_media_committed.png"), full_page=True)

            page.keyboard.press("Control+z")
            wait_saved(base, project.id, lambda saved: state(saved) == original)
            page.reload(wait_until="networkidle")
            page.wait_for_timeout(700)
            saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
            assert state(saved) == original

            select_range()
            page.mouse.move(start_x, start_y)
            page.mouse.down()
            page.mouse.move(end_x, end_y, steps=10)
            page.mouse.up()
            wait_saved(base, project.id, lambda saved: state(saved) == moved)
            page.reload(wait_until="networkidle")
            page.wait_for_timeout(700)
            saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
            assert state(saved) == moved
            page.screenshot(path=str(artifacts / "03_vertical_media_reloaded.png"), full_page=True)
            assert errors == []
            browser.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=4)
        except subprocess.TimeoutExpired:
            server.kill()
