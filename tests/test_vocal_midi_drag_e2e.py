import base64
import os
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from bdf_studio.core.models import Project, Track, TrackType
from bdf_studio.core.project_store import ProjectStore
from tests.browser_utils import (
    default_browser_executable,
    loopback_auth_headers,
    undo_depth,
    wait_for_undo_ready,
)
from tests.test_vocal_midi_drag_import import write_overlap_midi

ROOT = Path(__file__).resolve().parent.parent
ARTIFACTS = ROOT / "artifacts/e2e_screenshots/vocal_midi_drag_qa"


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
def test_vocal_midi_arrangement_drag_normal_ctrl_and_undo_browser(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    data = tmp_path / "data"
    project = Project(title="Vocal MIDI Drag QA", ppq=480)
    project.add_track(Track(name="Lead", type=TrackType.VOCAL, language="en"))
    store = ProjectStore(data / "projects")
    store.save(project)
    midi_path = write_overlap_midi(tmp_path / "overlap.mid", lyric="la")
    midi_b64 = base64.b64encode(midi_path.read_bytes()).decode("ascii")

    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(data)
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
            page.goto(base + "/?qa=vocal-midi-drag", wait_until="networkidle")
            page.wait_for_selector(".arrangement-view canvas", timeout=5000)
            page.wait_for_timeout(700)
            initial_undo_depth = undo_depth(page)

            def synthetic_drop(x: float, ctrl: bool):
                page.evaluate(
                    """({x, midiB64, ctrl}) => {
                      const bytes = Uint8Array.from(atob(midiB64), char => char.charCodeAt(0))
                      const file = new File([bytes], 'overlap.mid', { type: 'audio/midi' })
                      const transfer = new DataTransfer()
                      transfer.items.add(file)
                      const canvas = document.querySelector('.arrangement-content')
                      const rect = canvas.getBoundingClientRect()
                      const event = new DragEvent('drop', {
                        bubbles: true, cancelable: true, dataTransfer: transfer,
                        clientX: rect.left + x, clientY: rect.top + 41, ctrlKey: ctrl,
                      })
                      canvas.dispatchEvent(new DragEvent('dragover', { bubbles: true, cancelable: true, dataTransfer: transfer, clientX: rect.left + x, clientY: rect.top + 41, ctrlKey: ctrl }))
                      canvas.dispatchEvent(event)
                    }""",
                    {"x": x, "midiB64": midi_b64, "ctrl": ctrl},
                )

            # A normal file drop keeps ACE's documented monophonic vocal collapse:
            # overlapped content becomes melismatic continuation rather than extra tracks.
            synthetic_drop(340, False)
            deadline = time.time() + 5
            while time.time() < deadline:
                saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
                if saved["tracks"][0]["notes"]:
                    break
                time.sleep(0.15)
            saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
            assert len(saved["tracks"]) == 1
            lead = saved["tracks"][0]
            ui_error = page.evaluate("() => document.querySelector('.clip-tool-error')?.textContent || document.querySelector('.audio-tool-toast')?.textContent || ''")
            normal_notes = sorted(lead["notes"], key=lambda note: note["start_ticks"])
            assert len(normal_notes) == 2, f"ui={ui_error!r} console={errors!r}"
            normal_start = normal_notes[0]["start_ticks"]
            assert [(note["duration_ticks"], note["pitch"], note["lyric"]) for note in normal_notes] == [(240, 60, "la"), (720, 64, "-")]
            assert normal_notes[1]["start_ticks"] - normal_start == 240
            assert lead["vocal_clips"]
            assert all(note["clip_id"] for note in lead["notes"])
            wait_for_undo_ready(page, initial_undo_depth + 1)

            # Ctrl/⌘ modifies the same real external MIDI drop into deterministic
            # monophonic melody lanes. It is not a fake polyphonic vocal lane.
            synthetic_drop(800, True)
            deadline = time.time() + 5
            while time.time() < deadline:
                saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
                if len(saved["tracks"]) == 2:
                    break
                time.sleep(0.15)
            saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
            assert len(saved["tracks"]) == 2
            lead = saved["tracks"][0]
            split = saved["tracks"][1]
            assert split["type"] == "vocal"
            assert split["name"].endswith("voice 2")
            assert len(split["notes"]) == 1
            assert split["notes"][0]["pitch"] == 64
            assert split["notes"][0]["clip_id"] == split["vocal_clips"][0]["id"]
            lead_split_note = next(note for note in lead["notes"] if note["pitch"] == 60 and note["start_ticks"] > normal_start + 720)
            assert lead_split_note["duration_ticks"] == 960
            page.wait_for_selector(f'[data-track-id="{split["id"]}"]', timeout=5000)
            wait_for_undo_ready(page, initial_undo_depth + 2)

            # The drag import is one undoable arrangement transaction.
            page.keyboard.press("Control+z")
            deadline = time.time() + 5
            while time.time() < deadline:
                saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
                if len(saved["tracks"]) == 1:
                    break
                time.sleep(0.15)
            saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
            assert len(saved["tracks"]) == 1
            assert not any(note["start_ticks"] > normal_start + 720 for note in saved["tracks"][0]["notes"])

            page.reload(wait_until="networkidle")
            page.wait_for_timeout(700)
            saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
            assert len(saved["tracks"]) == 1
            assert [(note["pitch"], note["lyric"]) for note in saved["tracks"][0]["notes"]] == [(60, "la"), (64, "-")]
            assert page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth") == 0
            ARTIFACTS.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(ARTIFACTS / "01_vocal_midi_drag_import.png"), full_page=True)
            assert not errors, errors
            browser.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=3)
        except subprocess.TimeoutExpired:
            server.kill()
