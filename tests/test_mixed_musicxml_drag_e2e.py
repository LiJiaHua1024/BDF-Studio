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
from tests.browser_utils import default_browser_executable, loopback_auth_headers
from tests.test_vocal_musicxml_drag_import import write_mixed_musicxml

ROOT = Path(__file__).resolve().parent.parent
ARTIFACTS = ROOT / "artifacts/e2e_screenshots/mixed_musicxml_drag_qa"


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
def test_mixed_musicxml_arrangement_drag_and_undo_browser(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    data = tmp_path / "data"
    project = Project(title="Mixed MusicXML Drag QA", ppq=480)
    project.add_track(Track(name="Lead", type=TrackType.VOCAL, language="en"))
    store = ProjectStore(data / "projects")
    store.save(project)
    xml_path = write_mixed_musicxml(tmp_path / "mixed.musicxml")
    xml_b64 = base64.b64encode(xml_path.read_bytes()).decode("ascii")

    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(data)
    env["BDF_STUDIO_PORT"] = "8824"
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = "http://127.0.0.1:8824"
    try:
        wait_health(base)
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            page = browser.new_page(viewport={"width": 1400, "height": 900})
            errors = []
            page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
            page.goto(base + "/?qa=mixed-musicxml-drag", wait_until="networkidle")
            page.wait_for_selector(".arrangement-view canvas", timeout=5000)
            page.wait_for_timeout(700)

            page.evaluate(
                """({xmlB64}) => {
                  const bytes = Uint8Array.from(atob(xmlB64), char => char.charCodeAt(0))
                  const file = new File([bytes], 'mixed.musicxml', { type: 'application/vnd.recordare.musicxml+xml' })
                  const transfer = new DataTransfer()
                  transfer.items.add(file)
                  const canvas = document.querySelector('.arrangement-content')
                  const rect = canvas.getBoundingClientRect()
                  const init = { bubbles: true, cancelable: true, dataTransfer: transfer, clientX: rect.left + 340, clientY: rect.top + 41 }
                  canvas.dispatchEvent(new DragEvent('dragover', init))
                  canvas.dispatchEvent(new DragEvent('drop', init))
                }""",
                {"xmlB64": xml_b64},
            )
            deadline = time.time() + 5
            while time.time() < deadline:
                saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
                if len(saved["tracks"][0]["notes"]) == 3:
                    break
                time.sleep(0.15)
            saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
            lead = saved["tracks"][0]
            ui_error = page.evaluate("() => document.querySelector('.clip-tool-error')?.textContent || document.querySelector('.audio-tool-toast')?.textContent || ''")
            notes = sorted(lead["notes"], key=lambda note: note["start_ticks"])
            assert len(notes) == 3, f"ui={ui_error!r} console={errors!r}"
            assert [(note["duration_ticks"], note["pitch"], note["lyric"]) for note in notes] == [(480, 60, "Hel"), (960, 62, "lo"), (480, 64, "world")]
            assert notes[1]["start_ticks"] - notes[0]["start_ticks"] == 480
            assert notes[2]["start_ticks"] - notes[0]["start_ticks"] == 1440
            assert lead["vocal_clips"]
            assert all(note["clip_id"] == lead["vocal_clips"][0]["id"] for note in notes)
            keys = next(track for track in saved["tracks"] if track["type"] == "midi" and track["midi_clips"])
            assert keys["name"] == "Keys"
            assert len(keys["midi_clips"]) == 1
            assert keys["midi_clips"][0]["start_ticks"] == notes[0]["start_ticks"]
            assert [(note["start_ticks"], note["pitch"]) for note in keys["midi_clips"][0]["notes"]] == [(0, 48)]
            assert keys["midi_program"] == 0
            assert keys["midi_channel"] == 1

            page.keyboard.press("Control+z")
            page.wait_for_timeout(700)
            saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
            assert len(saved["tracks"]) == 1
            assert not saved["tracks"][0]["notes"]
            assert not any(track["midi_clips"] for track in saved["tracks"])

            page.evaluate(
                """({xmlB64}) => {
                  const bytes = Uint8Array.from(atob(xmlB64), char => char.charCodeAt(0))
                  const file = new File([bytes], 'mixed.musicxml', { type: 'application/vnd.recordare.musicxml+xml' })
                  const transfer = new DataTransfer(); transfer.items.add(file)
                  const canvas = document.querySelector('.arrangement-content')
                  const rect = canvas.getBoundingClientRect()
                  const init = { bubbles: true, cancelable: true, dataTransfer: transfer, clientX: rect.left + 340, clientY: rect.top + 41 }
                  canvas.dispatchEvent(new DragEvent('dragover', init)); canvas.dispatchEvent(new DragEvent('drop', init))
                }""",
                {"xmlB64": xml_b64},
            )
            page.wait_for_timeout(1000)
            page.reload(wait_until="networkidle")
            page.wait_for_timeout(700)
            saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
            assert len(saved["tracks"][0]["notes"]) == 3
            keys = next(track for track in saved["tracks"] if track["type"] == "midi" and len(track["midi_clips"]) == 1)
            assert keys["midi_program"] == 0
            assert keys["midi_channel"] == 1
            assert [(note["start_ticks"], note["pitch"]) for note in keys["midi_clips"][0]["notes"]] == [(0, 48)]
            assert page.locator(".arrangement-view").evaluate("el => el.scrollWidth <= el.clientWidth + 1")
            ARTIFACTS.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(ARTIFACTS / "01_mixed_musicxml_drag_import.png"), full_page=True)
            assert errors == []
            browser.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=4)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait(timeout=2)
