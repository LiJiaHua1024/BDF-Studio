import base64
import os
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from bdf_studio.core.models import Project, TempoPoint, Track, TrackType
from bdf_studio.core.project_store import ProjectStore
from tests.browser_utils import (
    default_browser_executable,
    loopback_auth_headers,
    undo_depth,
    wait_for_clip_error,
    wait_for_undo_ready,
)
from tests.test_audio_file_drag_import import write_wav

ROOT = Path(__file__).resolve().parent.parent
ARTIFACTS = ROOT / "artifacts/e2e_screenshots/audio_file_drag_qa"


def wait_health(base: str):
    deadline = time.time() + 10
    while time.time() < deadline:
        try:
            if httpx.get(f"{base}/api/health", timeout=0.5, headers=loopback_auth_headers()).status_code == 200:
                return
        except Exception:
            time.sleep(0.1)
    raise RuntimeError("server did not start")


def drop_files_script():
    return """({files, x, y}) => {
      const decode = value => Uint8Array.from(atob(value), char => char.charCodeAt(0))
      const transfer = new DataTransfer()
      for (const item of files) transfer.items.add(new File([decode(item.b64)], item.name, { type: item.type }))
      const canvas = document.querySelector('.arrangement-content')
      const rect = canvas.getBoundingClientRect()
      const init = { bubbles: true, cancelable: true, dataTransfer: transfer, clientX: rect.left + x, clientY: rect.top + y }
      canvas.dispatchEvent(new DragEvent('dragover', init))
      canvas.dispatchEvent(new DragEvent('drop', init))
    }"""


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_audio_file_arrangement_drag_and_undo_browser(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    data = tmp_path / "data"
    project = Project(title="Audio Drag QA", ppq=480)
    project.tempo_map = [TempoPoint(ticks=960, bpm=60.0)]
    project.add_track(Track(name="Existing Vocal", type=TrackType.VOCAL, language="en"))
    store = ProjectStore(data / "projects")
    store.save(project)
    lead = write_wav(tmp_path / "lead.wav", 0.5, 220.0)
    pad = write_wav(tmp_path / "pad.wav", 0.25, 330.0)
    lead_b64 = base64.b64encode(lead.read_bytes()).decode("ascii")
    pad_b64 = base64.b64encode(pad.read_bytes()).decode("ascii")
    midi_b64 = base64.b64encode(b"MThd\x00\x00\x00\x06\x00\x00\x00\x01\x00\x60MTrk\x00\x00\x00\x04\x00\xff\x2f\x00").decode("ascii")

    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(data)
    env["BDF_STUDIO_PORT"] = "8826"
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = "http://127.0.0.1:8826"
    try:
        wait_health(base)
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            page = browser.new_page(viewport={"width": 1400, "height": 900})
            errors = []
            page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
            page.goto(base + "/?qa=audio-file-drag", wait_until="networkidle")
            page.wait_for_selector(".arrangement-view canvas", timeout=5000)
            page.wait_for_timeout(700)
            initial_undo_depth = undo_depth(page)

            lead_files = [{"b64": lead_b64, "name": "lead.wav", "type": "audio/wav"}]
            batch_files = lead_files + [{"b64": pad_b64, "name": "pad.wav", "type": "audio/wav"}]

            # A single audio file on a vocal lane is a controlled no-op.
            page.evaluate(drop_files_script(), {"files": lead_files, "x": 224, "y": 40})
            wait_for_clip_error(page, "audio/accompaniment")
            assert len(httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()["tracks"]) == 1

            # Mixed audio+score payloads are now routed canonically; malformed score content is a loud atomic no-op.
            mixed_files = lead_files + [{"b64": midi_b64, "name": "melody.mid", "type": "audio/midi"}]
            page.evaluate(drop_files_script(), {"files": mixed_files, "x": 224, "y": 140})
            wait_for_clip_error(page, "MIDI file contains no vocal score notes")
            assert len(httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()["tracks"]) == 1

            # Empty-canvas batch: two files become two ordered audio lanes at tick 960.
            page.evaluate(drop_files_script(), {"files": batch_files, "x": 224, "y": 140})
            deadline = time.time() + 7
            while time.time() < deadline:
                saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
                if len(saved["tracks"]) == 3:
                    break
                time.sleep(0.15)
            saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
            ui_error = page.evaluate("() => document.querySelector('.clip-tool-error')?.textContent || document.querySelector('.audio-tool-toast')?.textContent || ''")
            assert [track["name"] for track in saved["tracks"]] == ["Existing Vocal", "Audio — lead", "Audio — pad"], f"ui={ui_error!r} console={errors!r}"
            imported = saved["tracks"][1:]
            assert [track["clips"][0]["start_ticks"] for track in imported] == [960, 960]
            assert [track["clips"][0]["duration_ticks"] for track in imported] == [240, 120]
            assert all(Path(track["clips"][0]["path"]).exists() for track in imported)
            wait_for_undo_ready(page, initial_undo_depth + 1)

            # Occupied-lane multi-file drops are explicit controlled no-ops in this bounded slice.
            before = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
            page.evaluate(drop_files_script(), {"files": batch_files, "x": 224, "y": 110})
            wait_for_clip_error(page, "empty arrangement canvas")
            assert httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()["tracks"] == before["tracks"]

            # A single file may merge onto the existing audio lane at its own snapped position.
            page.evaluate(drop_files_script(), {"files": lead_files, "x": 280, "y": 110})
            deadline = time.time() + 7
            while time.time() < deadline:
                saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
                if len(saved["tracks"][1]["clips"]) == 2:
                    break
                time.sleep(0.15)
            saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
            assert len(saved["tracks"]) == 3
            assert [clip["start_ticks"] for clip in saved["tracks"][1]["clips"]] == [960, 1200]
            wait_for_undo_ready(page, initial_undo_depth + 2)

            def wait_project(predicate, timeout=5.0):
                deadline = time.time() + timeout
                while time.time() < deadline:
                    current = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
                    if predicate(current):
                        return current
                    time.sleep(0.15)
                return httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()

            page.keyboard.press("Control+z")
            saved = wait_project(lambda current: len(current["tracks"]) > 1 and len(current["tracks"][1]["clips"]) == 1)
            assert len(saved["tracks"][1]["clips"]) == 1
            page.keyboard.press("Control+z")
            saved = wait_project(lambda current: len(current["tracks"]) == 1)
            assert len(saved["tracks"]) == 1

            page.keyboard.press("Control+Shift+z")
            wait_project(lambda current: len(current["tracks"]) == 3)
            page.keyboard.press("Control+Shift+z")
            wait_project(lambda current: len(current["tracks"]) > 1 and len(current["tracks"][1]["clips"]) == 2)
            page.reload(wait_until="networkidle")
            page.wait_for_timeout(900)
            saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
            assert [track["name"] for track in saved["tracks"]] == ["Existing Vocal", "Audio — lead", "Audio — pad"]
            assert len(saved["tracks"][1]["clips"]) == 2
            assert page.locator(".arrangement-view").evaluate("el => el.scrollWidth <= el.clientWidth + 1")
            ARTIFACTS.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(ARTIFACTS / "01_audio_file_drag_import.png"), full_page=True)
            assert len(errors) == 1
            assert errors[0].startswith("Failed to load resource: the server responded with a status of 422")
            browser.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=4)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait(timeout=2)
