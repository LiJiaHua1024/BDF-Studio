"""Notes drawn after the piano roll frames a voice's comfort range must keep integer pitches and save."""
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from bdf_studio.core.models import Project, Track, TrackType
from bdf_studio.core.project_store import ProjectStore
from tests.browser_utils import default_browser_executable, loopback_auth_headers

ROOT = Path(__file__).resolve().parent.parent


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_drawn_note_saves_when_the_editor_framed_a_fractional_comfort_range(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path(os.environ.get("BDF_STUDIO_CHROME") or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    data = tmp_path / "data"
    project = Project(title="Comfort framing")
    # The default voice has a fractional comfort range (60.0 to 67.6 semitones).
    project.add_track(Track(name="Lead", type=TrackType.VOCAL, language="zh"))
    ProjectStore(data / "projects").save(project)

    port = _free_port()
    env = dict(os.environ, BDF_STUDIO_DATA_DIR=str(data), BDF_STUDIO_PORT=str(port), PYTHONUTF8="1")
    server = subprocess.Popen(
        [sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    base = f"http://127.0.0.1:{port}"
    try:
        deadline = time.time() + 30
        while True:
            try:
                if httpx.get(f"{base}/api/health", timeout=0.5, headers=loopback_auth_headers()).status_code == 200:
                    break
            except httpx.TransportError:
                pass
            assert time.time() < deadline, "server did not start"
            time.sleep(0.1)

        def saved_notes() -> list[dict]:
            payload = httpx.get(f"{base}/api/projects/{project.id}", timeout=3, headers=loopback_auth_headers()).json()
            return payload["tracks"][0]["notes"]

        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            # A window this tall leaves too few rows for the default top pitch, so the editor re-frames.
            page = browser.new_page(viewport={"width": 1440, "height": 900}, locale="en-US")
            rejected: list[str] = []
            page.on("response", lambda r: rejected.append(r.url) if r.status == 422 else None)
            page.goto(base, wait_until="networkidle")
            page.wait_for_selector(".piano-roll-canvas", timeout=10000)
            page.wait_for_timeout(800)
            welcome_close = page.locator(".first-run-welcome-close")
            if welcome_close.count() and welcome_close.first.is_visible():
                welcome_close.first.click()
            # The editor re-frames when it is resized, by which time the voice profile has loaded.
            page.set_viewport_size({"width": 1440, "height": 860})
            page.wait_for_timeout(300)
            page.set_viewport_size({"width": 1440, "height": 900})
            page.wait_for_timeout(500)
            box = page.locator(".piano-roll-canvas").bounding_box()
            assert box
            page.keyboard.press("b")
            page.wait_for_timeout(80)
            page.mouse.move(box["x"] + 176, box["y"] + 58)
            page.mouse.down()
            page.mouse.move(box["x"] + 204, box["y"] + 58, steps=3)
            page.mouse.up()

            deadline = time.time() + 8
            while time.time() < deadline and not saved_notes() and not rejected:
                page.wait_for_timeout(200)
            browser.close()

        assert rejected == []
        notes = saved_notes()
        assert len(notes) == 1
        assert isinstance(notes[0]["pitch"], int)
    finally:
        server.terminate()
        try:
            server.wait(timeout=5)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait(timeout=5)
