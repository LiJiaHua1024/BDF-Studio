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
ARTIFACTS = ROOT / "artifacts/e2e_screenshots/arrangement_clipboard_shortcuts_qa"
PPQ = 480
PX_PER_BEAT = 112
LABEL_WIDTH = 0  # the arrangement canvas has no label gutter; the track rail is a separate element


def x_for_tick(ticks: int) -> float:
    return LABEL_WIDTH + (ticks / PPQ) * PX_PER_BEAT


def wait_health(base: str):
    deadline = time.time() + 10
    while time.time() < deadline:
        try:
            if httpx.get(f"{base}/api/health", timeout=0.5, headers=loopback_auth_headers()).status_code == 200:
                return
        except Exception:
            time.sleep(0.1)
    raise RuntimeError("server did not start")


def wait_saved(base: str, project_id: str, predicate, timeout=5):
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        last = httpx.get(f"{base}/api/projects/{project_id}", headers=loopback_auth_headers()).json()
        if predicate(last):
            return last
        time.sleep(0.12)
    raise AssertionError(f"timed out waiting for project state: {last}")


def clipboard_text_when_ready(page, predicate=None, timeout=3):
    deadline = time.time() + timeout
    text = ""
    while time.time() < deadline:
        try:
            text = page.evaluate("() => navigator.clipboard.readText()")
            if "bdf-studio-arrangement-clipboard" in text:
                payload = json.loads(text)
                if predicate is None or predicate(payload):
                    return text
        except Exception:
            pass
        time.sleep(0.1)
    raise AssertionError(f"expected BDF Studio system clipboard payload not written: {text[:160]}")


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_arrangement_ctrl_copy_paste_shortcuts_browser(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    data = tmp_path / "data"
    wav = tmp_path / "shortcut-source.wav"
    sr = 22050
    t = np.arange(sr * 2) / sr
    sf.write(wav, (0.12 * np.sin(2 * np.pi * 220 * t)).astype(np.float32), sr)

    project = Project(title="Arrangement Clipboard Shortcuts QA", ppq=PPQ)
    audio_track = Track(name="Audio", type=TrackType.AUDIO)
    project.tracks.append(audio_track)
    audio_track.clips.append(AudioClip(path=str(wav), start_ticks=0, duration_ticks=1920, label="Take"))
    midi_track = create_midi_track(project, "Keys")
    midi = MidiClip(start_ticks=0, duration_ticks=1920, name="Riff")
    midi.notes = [MidiNote(start_ticks=0, duration_ticks=960, pitch=60, velocity=110)]
    midi_track.midi_clips = [midi]
    store = ProjectStore(data / "projects")
    store.save(project)

    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(data)
    env["BDF_STUDIO_PORT"] = "8841"
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = "http://127.0.0.1:8841"
    try:
        wait_health(base)
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            context = browser.new_context(viewport={"width": 1700, "height": 900}, permissions=["clipboard-read", "clipboard-write"])
            page = context.new_page()
            errors = []
            page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
            page.goto(f"{base}/?qa=arrangement-clipboard-shortcuts", wait_until="networkidle")
            page.wait_for_timeout(1000)
            box = page.locator(".arrangement-view canvas").bounding_box()
            assert box

            def canvas_x(ticks):
                return box["x"] + x_for_tick(ticks)

            # Marquee a partial cross-type range, then copy it with Ctrl+C while
            # the pointer is over the arrangement canvas.
            page.mouse.move(canvas_x(240), box["y"] + 50)
            page.mouse.down()
            page.mouse.move(canvas_x(960), box["y"] + 110, steps=8)
            page.mouse.up()
            page.wait_for_timeout(180)
            page.keyboard.press("Control+c")
            range_clipboard_text = clipboard_text_when_ready(page, lambda payload: len(payload["audio"]) == 1 and len(payload["midi"]) == 1 and payload["audio"][0]["clip"]["duration_ticks"] == 720)
            range_payload = json.loads(range_clipboard_text)
            assert len(range_payload["audio"]) == 1
            assert len(range_payload["midi"]) == 1
            assert range_payload["audio"][0]["clip"]["duration_ticks"] == 720
            assert range_payload["midi"][0]["clip"]["duration_ticks"] == 720

            # Ctrl+V uses the same system-first validated paste pipeline and places
            # the copied range at the arrangement playhead.
            page.mouse.click(canvas_x(2400), box["y"] + 10)
            page.wait_for_timeout(120)
            page.keyboard.press("Control+v")
            wait_saved(base, project.id, lambda saved: len(next(t for t in saved["tracks"] if t["id"] == audio_track.id)["clips"]) == 2 and len(next(t for t in saved["tracks"] if t["id"] == midi_track.id)["midi_clips"]) == 2)
            saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
            pasted_audio = next(item for item in next(t for t in saved["tracks"] if t["id"] == audio_track.id)["clips"] if item["start_ticks"] == 2400)
            pasted_midi = next(item for item in next(t for t in saved["tracks"] if t["id"] == midi_track.id)["midi_clips"] if item["start_ticks"] == 2400)
            assert pasted_audio["duration_ticks"] == 720
            assert pasted_audio["offset_ticks"] == 240
            assert pasted_midi["duration_ticks"] == 720
            assert len(pasted_midi["notes"]) == 1

            # A whole MIDI clip selected in the arrangement copies through Ctrl+C.
            page.mouse.click(canvas_x(1200), box["y"] + 94)
            page.wait_for_timeout(120)
            page.keyboard.press("Control+c")
            midi_clipboard_text = clipboard_text_when_ready(page, lambda payload: len(payload["midi"]) == 1 and len(payload["audio"]) == 0 and payload["midi"][0]["clip"]["duration_ticks"] == 1920)
            midi_payload = json.loads(midi_clipboard_text)
            assert len(midi_payload["midi"]) == 1
            assert len(midi_payload["audio"]) == 0
            assert midi_payload["midi"][0]["clip"]["duration_ticks"] == 1920

            # Corrupt system payloads remain loud no-ops through the keyboard path.
            page.mouse.click(canvas_x(3360), box["y"] + 10)
            page.evaluate("""() => navigator.clipboard.writeText(JSON.stringify({
              application: 'bdf-studio', kind: 'bdf-studio-arrangement-clipboard', version: 1,
              audio: [], midi: 'corrupt', vocalRange: [], vocalWhole: null
            }))""")
            page.keyboard.press("Control+v")
            page.wait_for_selector(".clip-tool-error", timeout=3000)
            assert "invalid BDF Studio arrangement data" in page.locator(".clip-tool-error").inner_text()
            saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
            assert len(next(t for t in saved["tracks"] if t["id"] == midi_track.id)["midi_clips"]) == 2

            # Restoring the valid external payload pastes the whole MIDI clip at
            # the playhead on a compatible MIDI/AI-instrument target.
            page.evaluate("(text) => navigator.clipboard.writeText(text)", midi_clipboard_text)
            page.keyboard.press("Control+v")
            wait_saved(base, project.id, lambda saved: len(next(t for t in saved["tracks"] if t["id"] == midi_track.id)["midi_clips"]) == 3)
            saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
            pasted_whole_midi = next(item for item in next(t for t in saved["tracks"] if t["id"] == midi_track.id)["midi_clips"] if item["start_ticks"] == 3360)
            assert pasted_whole_midi["duration_ticks"] == 1920
            assert [(note["start_ticks"], note["pitch"]) for note in pasted_whole_midi["notes"]] == [(0, 60)]

            # A whole audio clip selected in the arrangement also uses Ctrl+C/V;
            # paste falls back to a compatible audio/accompaniment lane when the
            # currently selected track is MIDI.
            page.mouse.click(canvas_x(1200), box["y"] + 35)
            page.wait_for_timeout(120)
            page.keyboard.press("Control+c")
            audio_clipboard_text = clipboard_text_when_ready(page, lambda payload: len(payload["audio"]) == 1 and len(payload["midi"]) == 0 and payload["audio"][0]["clip"]["duration_ticks"] == 1920)
            audio_payload = json.loads(audio_clipboard_text)
            assert len(audio_payload["audio"]) == 1
            assert len(audio_payload["midi"]) == 0
            assert audio_payload["audio"][0]["clip"]["duration_ticks"] == 1920
            page.mouse.click(canvas_x(3840), box["y"] + 10)
            page.wait_for_timeout(150)
            page.keyboard.press("Control+v")
            wait_saved(base, project.id, lambda saved: len(next(t for t in saved["tracks"] if t["id"] == audio_track.id)["clips"]) == 3)
            saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
            pasted_whole_audio = next(item for item in next(t for t in saved["tracks"] if t["id"] == audio_track.id)["clips"] if item["start_ticks"] == 3840)
            assert pasted_whole_audio["duration_ticks"] == 1920
            assert pasted_whole_audio["offset_ticks"] == 0

            ARTIFACTS.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(ARTIFACTS / "01_ctrl_copy_paste_shortcuts.png"), full_page=True)
            (ARTIFACTS / "results.json").write_text(json.dumps({
                "range_copy": {"audio_items": len(range_payload["audio"]), "midi_items": len(range_payload["midi"])},
                "range_paste": {"audio_start": pasted_audio["start_ticks"], "midi_start": pasted_midi["start_ticks"], "duration": pasted_audio["duration_ticks"]},
                "whole_midi_paste": {"start": pasted_whole_midi["start_ticks"], "duration": pasted_whole_midi["duration_ticks"]},
                "whole_audio_paste": {"start": pasted_whole_audio["start_ticks"], "duration": pasted_whole_audio["duration_ticks"]},
                "corrupt_keyboard_payload_rejected": True,
                "console_errors": errors,
            }, indent=2))
            assert not [error for error in errors if "favicon" not in error]
            context.close()
            browser.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=3)
        except subprocess.TimeoutExpired:
            server.kill()
