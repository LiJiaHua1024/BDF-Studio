import os
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from bdf_studio.core.project_store import ProjectStore
from tests.browser_utils import default_browser_executable, loopback_auth_headers, show_global_lanes

ROOT = Path(__file__).resolve().parent.parent
ARTIFACTS = ROOT / "artifacts/e2e_screenshots/chord_arrangement_qa"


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
def test_chord_clip_move_copy_paste_duplicate_delete_undo_and_reload(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")
    data = tmp_path / "data"
    store = ProjectStore(data / "projects")
    project = store.create("Chord Arrangement QA")
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(data)
    env["BDF_STUDIO_PORT"] = "8817"
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = "http://127.0.0.1:8817"
    try:
        wait_health(base)
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            page = browser.new_page(viewport={"width": 1400, "height": 900})
            show_global_lanes(page)
            errors = []
            page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
            page.goto(base, wait_until="networkidle")
            page.wait_for_selector(".chord-lane canvas")
            ARTIFACTS.mkdir(parents=True, exist_ok=True)
            box = page.locator(".chord-lane canvas").bounding_box()
            assert box

            # Create the documented four-chord progression clip at the first measure.
            page.mouse.dblclick(box["x"] + 322, box["y"] + 30)
            deadline = time.time() + 5
            saved = None
            while time.time() < deadline:
                saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
                if saved.get("chord_track", {}).get("clips"):
                    break
                time.sleep(0.1)
            assert saved and len(saved["chord_track"]["clips"]) == 1
            source = saved["chord_track"]["clips"][0]
            assert source["start_ticks"] == 0
            measure = project.ppq * 4
            assert source["duration_ticks"] == measure * 4

            # Zoom fully out at the lane gutter anchor so measure-scale arrangement operations fit onscreen.
            for _ in range(12):
                page.evaluate("""([x, y]) => {
                  document.querySelector('.chord-lane canvas').dispatchEvent(new WheelEvent('wheel', { deltaY: 120, ctrlKey: true, bubbles: true, cancelable: true, clientX: x, clientY: y }))
                }""", [box["x"] + 196, box["y"] + 30])
                page.wait_for_timeout(35)
            px_per_beat = 32.0  # zoomTimelineAt clamps at this documented minimum
            def x_for_tick(ticks: float) -> float:
                return box["x"] + 196 + (ticks / project.ppq) * px_per_beat

            def wait_clip_count(count: int) -> dict:
                deadline = time.time() + 5
                while time.time() < deadline:
                    current = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
                    if len(current["chord_track"]["clips"]) == count:
                        return current
                    time.sleep(0.1)
                return httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()

            # Drag the whole clip exactly one measure right using the musical grid.
            page.mouse.move(x_for_tick(240), box["y"] + 30)
            page.mouse.down()
            page.mouse.move(x_for_tick(240 + measure), box["y"] + 30, steps=12)
            page.mouse.up()
            deadline = time.time() + 5
            while time.time() < deadline:
                saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
                if saved["chord_track"]["clips"][0]["start_ticks"] == measure:
                    break
                time.sleep(0.1)
            assert saved["chord_track"]["clips"][0]["start_ticks"] == measure

            # Move is undoable/redoable without losing the clip contents.
            page.keyboard.press("Control+z")
            page.wait_for_timeout(180)
            assert httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()["chord_track"]["clips"][0]["start_ticks"] == 0
            page.keyboard.press("Control+y")
            page.wait_for_timeout(180)
            assert httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()["chord_track"]["clips"][0]["start_ticks"] == measure

            # Copy through the clip context menu; overlap paste is honestly refused.
            page.mouse.click(x_for_tick(measure + 240), box["y"] + 30, button="right")
            page.locator('.chord-context-menu button', has_text="Copy chord clip").click()
            page.mouse.click(x_for_tick(measure * 2), box["y"] + 30, button="right")
            page.locator('.chord-context-menu button', has_text="Paste chord clip here").click()
            page.wait_for_selector('.chord-lane-error')
            assert "cannot overlap" in page.locator('.chord-lane-error').inner_text()
            assert page.locator('.chord-context-menu').count() == 0
            assert len(httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()["chord_track"]["clips"]) == 1
            page.locator('.chord-lane-error').click()

            # Duplicate places a deep copy immediately after the source looped/cycle end.
            page.mouse.click(x_for_tick(measure + 240), box["y"] + 30, button="right")
            page.locator('.chord-context-menu button', has_text="Duplicate chord clip").click()
            deadline = time.time() + 5
            while time.time() < deadline:
                saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
                if len(saved["chord_track"]["clips"]) == 2:
                    break
                time.sleep(0.1)
            assert len(saved["chord_track"]["clips"]) == 2
            duplicate = sorted(saved["chord_track"]["clips"], key=lambda item: item["start_ticks"])[1]
            assert duplicate["start_ticks"] == measure * 5
            assert duplicate["id"] != source["id"]
            assert duplicate["chords"][0]["id"] != source["chords"][0]["id"]

            # Remove the duplicate, then paste the clipboard copy into that empty measure-scale range.
            page.mouse.click(x_for_tick(measure * 5 + 240), box["y"] + 30, button="right")
            page.locator('.chord-context-menu button', has_text="Delete chord clip").click()
            assert len(wait_clip_count(1)["chord_track"]["clips"]) == 1
            page.mouse.click(x_for_tick(measure * 5), box["y"] + 30, button="right")
            page.locator('.chord-context-menu button', has_text="Paste chord clip here").click()
            deadline = time.time() + 5
            while time.time() < deadline:
                saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
                if len(saved["chord_track"]["clips"]) == 2:
                    break
                time.sleep(0.1)
            assert len(saved["chord_track"]["clips"]) == 2
            pasted = sorted(saved["chord_track"]["clips"], key=lambda item: item["start_ticks"])[1]
            assert pasted["start_ticks"] == measure * 5
            assert pasted["id"] not in {source["id"], duplicate["id"]}
            assert pasted["chords"][0]["id"] not in {source["chords"][0]["id"], duplicate["chords"][0]["id"]}
            page.screenshot(path=str(ARTIFACTS / "01_chord_clip_arrangement.png"))

            # Clipboard paste/delete are undoable and redoable.
            page.keyboard.press("Control+z")
            assert len(wait_clip_count(1)["chord_track"]["clips"]) == 1
            page.keyboard.press("Control+y")
            assert len(wait_clip_count(2)["chord_track"]["clips"]) == 2

            page.mouse.click(x_for_tick(measure * 5 + 240), box["y"] + 30, button="right")
            page.locator('.chord-context-menu button', has_text="Delete chord clip").click()
            assert len(wait_clip_count(1)["chord_track"]["clips"]) == 1

            page.reload(wait_until="networkidle")
            page.wait_for_selector('.chord-lane canvas')
            reloaded = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
            assert len(reloaded["chord_track"]["clips"]) == 1
            assert reloaded["chord_track"]["clips"][0]["start_ticks"] == measure
            overflow = page.evaluate("() => document.documentElement.scrollWidth - document.documentElement.clientWidth")
            assert overflow == 0
            assert errors == []
            browser.close()
    finally:
        server.kill()
        server.wait(timeout=5)
