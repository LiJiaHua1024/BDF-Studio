import os
import subprocess
import sys
import time
from pathlib import Path

import httpx
import mido
import pytest

from tests.browser_utils import (
    default_browser_executable,
    dismiss_first_run_welcome,
    loopback_auth_headers,
)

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
def test_transport_import_menu_layout_and_midi_import(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    midi_path = tmp_path / "transport-menu.mid"
    midi = mido.MidiFile(ticks_per_beat=480)
    track = mido.MidiTrack()
    track.append(mido.MetaMessage("track_name", name="Lead", time=0))
    track.append(mido.Message("note_on", note=60, velocity=90, time=0))
    track.append(mido.Message("note_off", note=60, velocity=0, time=480))
    midi.tracks.append(track)
    midi.save(midi_path)

    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(tmp_path / "data")
    env["BDF_STUDIO_PORT"] = "8823"
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = "http://127.0.0.1:8823"
    try:
        wait_health(base)
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            page = browser.new_page(viewport={"width": 1400, "height": 900}, locale="en-US")
            dismiss_first_run_welcome(page)
            errors = []
            page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
            page.goto(base, wait_until="networkidle")
            page.wait_for_timeout(600)

            metrics = page.evaluate(
                """() => {
                  const bar = document.querySelector('.transport-bar')
                  const rect = sel => document.querySelector(sel)?.getBoundingClientRect()
                  return {
                    overflow: bar.scrollWidth - bar.clientWidth,
                    projectAction: rect('.project-action')?.width || 0,
                    loop: rect('.transport-controls .loop-toggle')?.width || 0,
                    importWrap: rect('.import-menu-wrap')?.width || 0,
                  }
                }"""
            )
            assert metrics["overflow"] == 0
            assert metrics["projectAction"] >= 26
            assert metrics["loop"] >= 26
            assert metrics["importWrap"] < 70
            assert page.locator(".project-action").get_attribute("aria-label") == "Project manager"
            assert page.locator(".transport-controls .loop-toggle").get_attribute("aria-label") == "Loop playback"

            page.locator(".import-menu-button").click()
            assert page.locator('.import-menu-popover [role="menuitem"]').count() == 3
            hit = page.evaluate(
                """() => {
                  const item = document.querySelector('.import-menu-popover [role="menuitem"]')
                  const rect = item.getBoundingClientRect()
                  const hit = document.elementFromPoint(rect.x + 12, rect.y + 12)
                  return { inside: item.contains(hit), tag: hit?.tagName || '', cls: hit?.className || '' }
                }"""
            )
            assert hit["inside"], hit
            with page.expect_file_chooser() as chooser_info:
                page.get_by_role("menuitem", name="MIDI / MusicXML").click()
            assert page.locator(".import-menu-popover").count() == 0
            chooser_info.value.set_files(str(midi_path))
            page.wait_for_function("document.querySelector('.title-input').value.includes('transport-menu')", timeout=8000)

            page.set_viewport_size({"width": 1100, "height": 900})
            page.wait_for_timeout(250)
            assert page.evaluate("document.querySelector('.transport-bar').scrollWidth - document.querySelector('.transport-bar').clientWidth") == 0
            page.locator(".import-menu-button").click()
            box = page.locator(".import-menu-popover").bounding_box()
            assert box and box["x"] >= 0 and box["x"] + box["width"] <= 1100
            page.keyboard.press("Escape")
            assert page.locator(".import-menu-popover").count() == 0
            assert not errors, errors[:3]
            browser.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=5)
        except subprocess.TimeoutExpired:
            server.kill()
