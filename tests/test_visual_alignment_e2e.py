import os
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from tests.browser_utils import default_browser_executable, loopback_auth_headers, show_global_lanes

ROOT = Path(__file__).resolve().parent.parent
ARTIFACTS = ROOT / "artifacts/e2e_screenshots/visual_alignment_qa"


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
def test_ace_visual_alignment_layout_and_context_panel(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(tmp_path / "data")
    env["BDF_STUDIO_PORT"] = "8812"
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = "http://127.0.0.1:8812"
    try:
        wait_health(base)
        project = httpx.post(f"{base}/api/projects", json={"title": "Visual Alignment QA"}, headers=loopback_auth_headers()).json()
        track = httpx.post(f"{base}/api/projects/{project['id']}/midi-tracks", json={"name": "Keys"}, headers=loopback_auth_headers()).json()["track"]
        clip = httpx.post(f"{base}/api/projects/{project['id']}/midi-clips", json={"track_id": track["id"], "start_ticks": 0, "duration_ticks": 1920, "name": "Verse keys"}, headers=loopback_auth_headers()).json()["clip"]
        notes = []
        for start, pitches in [(0, [60, 64, 67]), (480, [62, 65, 69]), (960, [59, 62, 67]), (1440, [60, 64, 69])]:
            for pitch in pitches:
                notes.append({"start_ticks": start, "duration_ticks": 420, "pitch": pitch, "velocity": 96})
        assert httpx.put(f"{base}/api/projects/{project['id']}/midi-clips/{clip['id']}/notes", json={"notes": notes}, headers=loopback_auth_headers()).status_code == 200

        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            results = {}
            for width, height, label in [(1400, 900, "wide"), (1120, 800, "narrow")]:
                page = browser.new_page(viewport={"width": width, "height": height})
                show_global_lanes(page)
                errors = []
                page.on("console", lambda message, errs=errors: errs.append(message.text) if message.type == "error" else None)
                page.goto(base, wait_until="networkidle")
                page.wait_for_timeout(650)
                assert page.locator(".studio-drawer").count() == 0
                landing = page.evaluate("""(() => {
                  const transport = document.querySelector('.transport-bar')
                  const lanes = Array.from(document.querySelectorAll('.tempo-lane,.signature-lane,.chord-lane')).map(el => Math.round(el.getBoundingClientRect().height))
                  return {
                    topOverflow: transport ? transport.scrollWidth - transport.clientWidth : 999,
                    horizontalOverflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
                    laneHeights: lanes,
                  }
                })()""")
                assert landing["topOverflow"] == 0
                assert landing["horizontalOverflow"] == 0
                assert landing["laneHeights"] == [43, 42, 46]

                page.locator("[data-track-id]").nth(1).click()
                page.locator(".studio-drawer-toggle").click()
                page.wait_for_selector(".right-panel.studio-drawer")
                page.wait_for_timeout(350)
                metrics = page.evaluate("""(() => {
                  const transport = document.querySelector('.transport-bar')
                  const right = document.querySelector('.right-panel')
                  const lanes = Array.from(document.querySelectorAll('.tempo-lane,.signature-lane,.chord-lane')).map(el => Math.round(el.getBoundingClientRect().height))
                  return {
                    topOverflow: transport ? transport.scrollWidth - transport.clientWidth : 999,
                    rightOverflow: right ? right.scrollWidth - right.clientWidth : 999,
                    horizontalOverflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
                    laneHeights: lanes,
                    panelClass: right?.className || '',
                    midiContextVisible: document.body.innerText.includes('MIDI TRACK'),
                    renderVocalCount: document.querySelectorAll('.render-button').length,
                  }
                })()""")
                assert metrics["topOverflow"] == 0
                assert metrics["rightOverflow"] == 0
                assert metrics["horizontalOverflow"] == 0
                assert metrics["laneHeights"] == [43, 42, 46]
                assert "no-vocal-track" in metrics["panelClass"]
                assert metrics["midiContextVisible"] is True
                assert metrics["renderVocalCount"] == 0
                ARTIFACTS.mkdir(parents=True, exist_ok=True)
                page.screenshot(path=str(ARTIFACTS / f"{label}_midi_context.png"), full_page=True)

                page.locator("[data-track-id]").first.locator(".track-name").click()
                page.wait_for_timeout(350)
                vocal = page.evaluate("""(() => ({
                  panelClass: document.querySelector('.right-panel')?.className || '',
                  renderVocalCount: document.querySelectorAll('.render-button').length,
                  // Stage 4A replaced the voice card with the Singer & Voice reference-singer picker.
                  voiceVisible: Boolean(document.querySelector('#inspector-voice .voice-select-wrap')?.getClientRects().length),
                }))()""")
                assert "vocal-track-panel" in vocal["panelClass"]
                assert vocal["renderVocalCount"] == 1
                assert vocal["voiceVisible"] is True
                if label == "wide":
                    page.screenshot(path=str(ARTIFACTS / "wide_vocal_context.png"), full_page=True)
                assert errors == []
                results[label] = {"layout": metrics, "vocal": vocal}
                page.close()
            (ARTIFACTS / "results.json").write_text(__import__('json').dumps(results, indent=2), encoding="utf-8")
            browser.close()
    finally:
        server.kill()
        server.wait(timeout=5)
