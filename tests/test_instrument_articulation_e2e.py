import os
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from tests.browser_utils import default_browser_executable, loopback_auth_headers

ROOT = Path(__file__).resolve().parent.parent
ARTIFACTS = ROOT / "artifacts/e2e_screenshots/instrument_articulation_qa"


def wait_health(base: str):
    deadline = time.time() + 10
    while time.time() < deadline:
        try:
            if httpx.get(f"{base}/api/health", timeout=0.5, headers=loopback_auth_headers()).status_code == 200:
                return
        except Exception:
            time.sleep(0.1)
    raise RuntimeError("server did not start")


def project_with_ai_clip(base: str):
    project = httpx.post(f"{base}/api/projects", json={"title": "Instrument articulation QA"}, headers=loopback_auth_headers()).json()
    track = project["tracks"][0]
    track.update({
        "type": "ai_instrument",
        "name": "Solo violin",
        "voice_id": "",
        "language": "",
        "notes": [],
        "vocal_clips": [],
        "instrument_name": "violin",
        "instrument_backend": "midi-ddsp",
        "midi_program": 40,
        "midi_clips": [{
            "id": "midiclip_articulation",
            "name": "Instrument Clip",
            "start_ticks": 0,
            "duration_ticks": 3840,
            "notes": [{
                "id": "midinote_articulation",
                "start_ticks": 0,
                "duration_ticks": 480,
                "pitch": 60,
                "velocity": 100,
                "articulation": "smart",
            }],
            "controller_curves": {},
            "disabled": False,
            "color": None,
            "fade_in_ticks": 0,
            "fade_out_ticks": 0,
        }],
    })
    response = httpx.put(f"{base}/api/projects/{project['id']}", json=project, headers=loopback_auth_headers())
    assert response.status_code == 200, response.text
    return project["id"]


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_ai_instrument_articulation_browser_slice(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(tmp_path / "data")
    env["BDF_STUDIO_PORT"] = "8825"
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = "http://127.0.0.1:8825"
    try:
        wait_health(base)
        project_id = project_with_ai_clip(base)
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            page = browser.new_page(viewport={"width": 1400, "height": 900})
            console_errors = []
            network_failures = []
            page.on("console", lambda message: console_errors.append(message.text) if message.type == "error" else None)
            page.on("requestfailed", lambda request: network_failures.append(request.url))
            page.goto(f"{base}/?task336={int(time.time() * 1000)}", wait_until="networkidle")
            page.wait_for_selector(".general-midi-editor", timeout=5000)
            assert page.locator('select[aria-label="Articulation"]').count() == 1
            select = page.locator('select[aria-label="Articulation"]')
            assert select.is_disabled()

            canvas = page.locator(".general-midi-canvas-wrap canvas")
            box = canvas.bounding_box()
            assert box
            # topPitch=84, rowHeight=12, ruler offset 26: pitch C4/60 centers near y=320.
            page.mouse.click(box["x"] + 82, box["y"] + 320)
            page.wait_for_timeout(250)
            assert not select.is_disabled(), "seeded note was not selected at the deterministic pitch-row hit point"
            select.select_option("pizzicato")
            page.wait_for_timeout(550)
            state = httpx.get(f"{base}/api/projects/{project_id}", headers=loopback_auth_headers()).json()
            note = state["tracks"][0]["midi_clips"][0]["notes"][0]
            assert note["articulation"] == "pizzicato"

            page.keyboard.press("ControlOrMeta+c")
            page.keyboard.press("ControlOrMeta+v")
            page.wait_for_timeout(550)
            state = httpx.get(f"{base}/api/projects/{project_id}", headers=loopback_auth_headers()).json()
            notes = state["tracks"][0]["midi_clips"][0]["notes"]
            assert len(notes) == 2
            assert {note["articulation"] for note in notes} == {"pizzicato"}

            page.keyboard.press("ControlOrMeta+z")
            page.wait_for_timeout(550)
            state = httpx.get(f"{base}/api/projects/{project_id}", headers=loopback_auth_headers()).json()
            assert len(state["tracks"][0]["midi_clips"][0]["notes"]) == 1

            page.reload(wait_until="networkidle")
            page.wait_for_selector(".general-midi-editor", timeout=5000)
            state = httpx.get(f"{base}/api/projects/{project_id}", headers=loopback_auth_headers()).json()
            assert state["tracks"][0]["midi_clips"][0]["notes"][0]["articulation"] == "pizzicato"
            assert "Glissando and scoop render as continuous pitch contours through MIDI-DDSP" in (page.locator('select[aria-label="Articulation"]').get_attribute("title") or "")

            # The expanded bounded subset is user-visible and persists through the same
            # durable project path. Scoop is deterministic even for the first lane note;
            # backend/MIDI-export tests cover context-dependent glissando and arp-fall.
            option_labels = page.locator('select[aria-label="Articulation"] option').all_text_contents()
            assert any(item == "Glissando" for item in option_labels)
            assert any(item == "Scoop" for item in option_labels)
            assert any("Arp-fall (stepped)" in item for item in option_labels)
            box = canvas.bounding_box()
            assert box
            page.mouse.click(box["x"] + 82, box["y"] + 320)
            page.wait_for_timeout(250)
            select = page.locator('select[aria-label="Articulation"]')
            assert not select.is_disabled()
            select.select_option("scoop")
            page.wait_for_timeout(550)
            state = httpx.get(f"{base}/api/projects/{project_id}", headers=loopback_auth_headers()).json()
            assert state["tracks"][0]["midi_clips"][0]["notes"][0]["articulation"] == "scoop"
            page.reload(wait_until="networkidle")
            page.wait_for_selector(".general-midi-editor", timeout=5000)
            state = httpx.get(f"{base}/api/projects/{project_id}", headers=loopback_auth_headers()).json()
            assert state["tracks"][0]["midi_clips"][0]["notes"][0]["articulation"] == "scoop"

            ARTIFACTS.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(ARTIFACTS / "01_articulation_editor.png"), full_page=True)
            page.set_viewport_size({"width": 900, "height": 700})
            page.wait_for_timeout(350)
            assert page.locator('select[aria-label="Articulation"]').count() == 1
            page.screenshot(path=str(ARTIFACTS / "02_narrow_layout.png"), full_page=True)
            assert not console_errors, console_errors
            assert not [url for url in network_failures if "/api/events" not in url], network_failures
            browser.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=3)
        except subprocess.TimeoutExpired:
            server.kill()
