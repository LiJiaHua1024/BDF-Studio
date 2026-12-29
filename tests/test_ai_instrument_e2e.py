import os
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from tests.browser_utils import default_browser_executable, loopback_auth_headers

ROOT = Path(__file__).resolve().parent.parent
ARTIFACTS = ROOT / "artifacts/e2e_screenshots/ai_instrument_qa"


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
def test_ai_instrument_track_browser_foundation(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(tmp_path / "data")
    env["BDF_STUDIO_PORT"] = "8813"
    env["BDF_STUDIO_MIDI_DDSP_EXECUTABLE"] = str(tmp_path / "missing-midi-ddsp")
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = "http://127.0.0.1:8813"
    try:
        wait_health(base)
        catalog = httpx.get(f"{base}/api/instruments", headers=loopback_auth_headers()).json()
        assert catalog["backend"] == "midi-ddsp"
        assert "Apache-2.0 MIDI-DDSP/URMP" in catalog["truth_boundary"]
        project = httpx.post(f"{base}/api/projects", json={"title": "AI Instrument QA"}, headers=loopback_auth_headers()).json()
        track = httpx.post(f"{base}/api/projects/{project['id']}/ai-instrument-tracks", json={"instrument_name": "violin", "name": "Solo violin"}, headers=loopback_auth_headers()).json()["track"]
        assert track["type"] == "ai_instrument"
        clip = httpx.post(f"{base}/api/projects/{project['id']}/midi-clips", json={"track_id": track["id"], "start_ticks": 0, "duration_ticks": 1920, "name": "Theme"}, headers=loopback_auth_headers()).json()["clip"]
        response = httpx.put(f"{base}/api/projects/{project['id']}/midi-clips/{clip['id']}/notes", json={"notes": [
            {"start_ticks": 0, "duration_ticks": 480, "pitch": 69, "velocity": 100},
            {"start_ticks": 480, "duration_ticks": 480, "pitch": 72, "velocity": 96},
        ]}, headers=loopback_auth_headers())
        assert response.status_code == 200, response.text
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            page = browser.new_page(viewport={"width": 1400, "height": 900})
            errors = []
            page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
            page.goto(base, wait_until="networkidle")
            page.wait_for_timeout(700)
            page.locator("[data-track-id]").nth(1).click()
            page.wait_for_timeout(400)
            if page.locator(".studio-drawer").count() == 0:
                page.locator(".studio-drawer-toggle").click()
                page.wait_for_selector(".studio-drawer")
            page.wait_for_timeout(200)
            metrics = page.evaluate("""(() => ({
              text: document.body.innerText,
              renderButtons: Array.from(document.querySelectorAll('.render-button')).map(el => ({text: el.textContent, disabled: el.disabled})),
              selectValue: document.querySelector('.track-context-section select')?.value || '',
              editorTitle: document.querySelector('.v2-clip-title-btn')?.textContent || '',
              articulationTitle: document.querySelector('.general-midi-editor select[aria-label="Articulation"]')?.getAttribute('title') || '',
              horizontalOverflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
            }))()""")
            assert metrics["selectValue"] == "violin"
            assert "Theme" in metrics["editorTitle"] and "Solo violin" in metrics["editorTitle"]
            # Stage 4A removed the always-visible .midi-editor-truth sentence; the
            # articulation selector title is the current in-editor MIDI-DDSP disclosure.
            assert "continuous pitch contours through MIDI-DDSP" in metrics["articulationTitle"]
            assert metrics["renderButtons"] == [{"text": "Render instrument", "disabled": False}]
            assert metrics["horizontalOverflow"] == 0

            # Instrument Unison is editable real project state, persists across reload, and keeps truthful bounded-control messaging visible.
            page.get_by_text("Unison instruments", exact=True).click()
            page.wait_for_timeout(550)
            assert page.locator(".instrument-unison-panel input[type=checkbox]").first.is_checked()
            page.get_by_text("Add unison instrument", exact=True).click()
            page.wait_for_timeout(550)
            page.get_by_label("Instrument unison layer 2").select_option("cello")
            page.wait_for_timeout(550)
            state = httpx.get(f"{base}/api/projects/{project['id']}", headers=loopback_auth_headers()).json()
            ai_track = next(item for item in state["tracks"] if item["id"] == track["id"])
            assert ai_track["instrument_unison_enabled"] is True
            assert [layer["instrument_name"] for layer in ai_track["instrument_unison_layers"]] == ["violin", "cello"]
            # Stage 4A removed the explanatory sentence; the bounded Offset/Spread
            # controls remain the current truthful surface for the same behavior.
            assert page.get_by_label("Instrument unison offset").get_attribute("max") == "50"
            assert page.get_by_label("Instrument unison spread").get_attribute("max") == "1"
            page.reload(wait_until="networkidle")
            page.wait_for_timeout(650)
            page.locator("[data-track-id]").nth(1).click()
            page.wait_for_timeout(450)
            if page.locator(".studio-drawer").count() == 0:
                page.locator(".studio-drawer-toggle").click()
                page.wait_for_selector(".studio-drawer")
            page.wait_for_timeout(200)
            assert page.locator(".instrument-unison-panel input[type=checkbox]").first.is_checked()
            assert page.get_by_label("Instrument unison layer 2").input_value() == "cello"
            assert page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth") == 0

            # Custom instrument Unison presets are locally persistent and can re-enable/apply exact layer state.
            preset_disclosure = page.locator(".instrument-unison-panel .unison-presets-disclosure")
            if preset_disclosure.get_attribute("data-open") != "true":
                preset_disclosure.locator(".bdf-disclosure-summary").click()
            page.get_by_label("Instrument unison preset name").fill("Browser strings")
            page.get_by_label("Instrument unison preset tags").fill("strings, browser")
            page.get_by_text("Save preset", exact=True).click()
            page.wait_for_timeout(700)
            assert "Browser strings" in page.locator(".instrument-unison-panel .unison-preset-list").inner_text()
            page.locator(".instrument-unison-panel input[type=checkbox]").first.click()
            page.wait_for_timeout(550)
            assert not page.locator(".instrument-unison-panel input[type=checkbox]").first.is_checked()
            # Stage 4A keeps the preset library inside the enabled unison body; re-enable
            # unison before opening the disclosure and applying the saved preset.
            page.locator(".instrument-unison-panel input[type=checkbox]").first.click()
            page.wait_for_timeout(550)
            preset_disclosure = page.locator(".instrument-unison-panel .unison-presets-disclosure")
            if preset_disclosure.get_attribute("data-open") != "true":
                preset_disclosure.locator(".bdf-disclosure-summary").click()
            apply_button = page.locator(".instrument-unison-panel .unison-preset-row").first.get_by_text("Apply", exact=True)
            apply_button.scroll_into_view_if_needed()
            apply_button.click()
            page.wait_for_timeout(750)
            assert page.locator(".instrument-unison-panel input[type=checkbox]").first.is_checked()
            assert page.get_by_label("Instrument unison layer 2").input_value() == "cello"
            state = httpx.get(f"{base}/api/projects/{project['id']}", headers=loopback_auth_headers()).json()
            ai_track = next(item for item in state["tracks"] if item["id"] == track["id"])
            assert ai_track["instrument_unison_enabled"] is True
            assert len(ai_track["instrument_unison_layers"]) == 2

            overlap = httpx.put(f"{base}/api/projects/{project['id']}/midi-clips/{clip['id']}/notes", json={"notes": [
                {"start_ticks": 0, "duration_ticks": 960, "pitch": 69, "velocity": 100},
                {"start_ticks": 480, "duration_ticks": 480, "pitch": 72, "velocity": 96},
            ]}, headers=loopback_auth_headers())
            assert overlap.status_code == 200, overlap.text
            unavailable = httpx.post(f"{base}/api/projects/{project['id']}/render/instrument", json={"track_id": track["id"]}, headers=loopback_auth_headers())
            assert unavailable.status_code == 422
            assert "overlapping" not in unavailable.text.lower()
            assert "monophonic" not in unavailable.text.lower()
            page.wait_for_function(
                "() => (document.querySelector('.v2-gm-overlap-badge')?.textContent || '').includes('Polyphonic lanes active')",
                timeout=5000,
            )
            warning = page.locator(".v2-gm-overlap-badge").inner_text()
            assert "Polyphonic lanes active" in warning
            assert "render will fail" not in warning
            ARTIFACTS.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(ARTIFACTS / "ai_instrument_context.png"), full_page=True)
            assert errors == []
            browser.close()
    finally:
        server.terminate()
        server.wait(timeout=5)
