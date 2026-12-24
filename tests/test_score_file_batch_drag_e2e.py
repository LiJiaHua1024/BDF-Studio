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
from tests.test_score_file_batch_import import write_ufdata
from tests.test_vocal_musicxml_drag_import import write_vocal_musicxml

ROOT = Path(__file__).resolve().parent.parent
ARTIFACTS = ROOT / "artifacts/e2e_screenshots/score_file_batch_drag_qa"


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
def test_multi_score_file_arrangement_drag_and_undo_browser(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    data = tmp_path / "data"
    project = Project(title="Score Batch Drag QA", ppq=480)
    project.add_track(Track(name="Existing", type=TrackType.VOCAL, language="en"))
    store = ProjectStore(data / "projects")
    store.save(project)
    xml_path = write_vocal_musicxml(tmp_path / "lead.musicxml")
    ufdata_path = write_ufdata(tmp_path / "choir.ufdata")
    xml_b64 = base64.b64encode(xml_path.read_bytes()).decode("ascii")
    ufdata_b64 = base64.b64encode(ufdata_path.read_bytes()).decode("ascii")

    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(data)
    env["BDF_STUDIO_PORT"] = "8825"
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = "http://127.0.0.1:8825"
    try:
        wait_health(base)
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            page = browser.new_page(viewport={"width": 1400, "height": 900})
            errors = []
            page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
            page.goto(base + "/?qa=score-file-batch-drag", wait_until="networkidle")
            page.wait_for_selector(".arrangement-view canvas", timeout=5000)
            page.wait_for_timeout(700)

            page.evaluate(
                """({xmlB64, ufdataB64}) => {
                  const decode = value => Uint8Array.from(atob(value), char => char.charCodeAt(0))
                  const xml = new File([decode(xmlB64)], 'lead.musicxml', { type: 'application/vnd.recordare.musicxml+xml' })
                  const ufdata = new File([decode(ufdataB64)], 'choir.ufdata', { type: 'application/json' })
                  const transfer = new DataTransfer()
                  transfer.items.add(xml); transfer.items.add(ufdata)
                  const canvas = document.querySelector('.arrangement-content')
                  const rect = canvas.getBoundingClientRect()
                  const init = { bubbles: true, cancelable: true, dataTransfer: transfer, clientX: rect.left + 340, clientY: rect.top + 220 }
                  canvas.dispatchEvent(new DragEvent('dragover', init))
                  canvas.dispatchEvent(new DragEvent('drop', init))
                }""",
                {"xmlB64": xml_b64, "ufdataB64": ufdata_b64},
            )
            deadline = time.time() + 6
            while time.time() < deadline:
                saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
                if len(saved["tracks"]) == 4:
                    break
                time.sleep(0.15)
            saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
            ui_error = page.evaluate("() => document.querySelector('.clip-tool-error')?.textContent || document.querySelector('.audio-tool-toast')?.textContent || ''")
            assert [track["name"] for track in saved["tracks"]] == ["Existing", "Lead Vocal", "Lead", "Harmony"], f"ui={ui_error!r} console={errors!r}"
            imported = saved["tracks"][1:]
            assert [track["notes"][0]["start_ticks"] for track in imported] == [imported[0]["notes"][0]["start_ticks"]] * 3
            assert all(track["vocal_clips"] and track["notes"][0]["clip_id"] == track["vocal_clips"][0]["id"] for track in imported)

            page.keyboard.press("Control+z")
            page.wait_for_timeout(800)
            saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
            assert len(saved["tracks"]) == 1

            page.keyboard.press("Control+Shift+z")
            page.wait_for_timeout(900)
            page.reload(wait_until="networkidle")
            page.wait_for_timeout(700)
            saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
            assert [track["name"] for track in saved["tracks"]] == ["Existing", "Lead Vocal", "Lead", "Harmony"]
            assert page.locator(".arrangement-view").evaluate("el => el.scrollWidth <= el.clientWidth + 1")
            ARTIFACTS.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(ARTIFACTS / "01_score_file_batch_drag_import.png"), full_page=True)
            assert errors == []
            browser.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=4)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait(timeout=2)
