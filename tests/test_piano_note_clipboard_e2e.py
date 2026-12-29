import json
import os
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from tests.browser_utils import (
    default_browser_executable,
    dismiss_first_run_welcome,
    loopback_auth_headers,
    open_clip_editor_actions,
)

ROOT = Path(__file__).resolve().parent.parent
ARTIFACTS = ROOT / "artifacts/e2e_screenshots/piano_note_clipboard_qa"


def wait_health(base: str):
    deadline = time.time() + 10
    while time.time() < deadline:
        try:
            if httpx.get(f"{base}/api/health", timeout=0.5, headers=loopback_auth_headers()).status_code == 200:
                return
        except Exception:
            time.sleep(0.1)
    raise RuntimeError("server did not start")


def wait_project(base: str, project_id: str, predicate, timeout=5):
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        last = httpx.get(f"{base}/api/projects/{project_id}", headers=loopback_auth_headers()).json()
        if predicate(last):
            return last
        time.sleep(0.12)
    raise AssertionError(f"timed out waiting for project state: {last}")


def clipboard_text_when_ready(page, predicate=None, timeout=3):
    deadline = time.time() + timeout
    text = ""
    while time.time() < deadline:
        try:
            text = page.evaluate("() => navigator.clipboard.readText()")
            if "bdf-studio-piano-note-clipboard" in text:
                payload = json.loads(text)
                if predicate is None or predicate(payload):
                    return text
        except Exception:
            pass
        time.sleep(0.1)
    raise AssertionError(f"expected BDF Studio note clipboard payload not written: {text[:160]}")


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_piano_note_clipboard_system_reload_and_validation_browser(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(tmp_path / "data")
    env["BDF_STUDIO_PORT"] = "8842"
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = "http://127.0.0.1:8842"
    try:
        wait_health(base)
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            context = browser.new_context(viewport={"width": 1400, "height": 900}, permissions=["clipboard-read", "clipboard-write"])
            page = context.new_page()
            dismiss_first_run_welcome(page)
            errors = []
            page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
            page.goto(f"{base}/?qa=piano-note-clipboard", wait_until="networkidle")
            page.locator(".new-project").click()
            page.wait_for_timeout(350)
            box = page.locator(".piano-roll-canvas").bounding_box()
            assert box

            def drag_note(x, y, w=55):
                page.mouse.move(box["x"] + x, box["y"] + y)
                page.mouse.down()
                page.mouse.move(box["x"] + x + w, box["y"] + y, steps=4)
                page.mouse.up()
                page.wait_for_timeout(80)

            page.locator('button[title="Note Brush (B); drag to draw, hold Ctrl/⌘ for off-grid editing"]').click()
            drag_note(140, 315)
            drag_note(275, 285)
            page.wait_for_timeout(900)
            project_id = httpx.get(f"{base}/api/projects", headers=loopback_auth_headers()).json()[0]["id"]
            project = httpx.get(f"{base}/api/projects/{project_id}", headers=loopback_auth_headers()).json()
            notes = sorted(project["tracks"][0]["notes"], key=lambda note: note["start_ticks"])
            assert len(notes) == 2
            notes[0].update({
                "lyric": "你",
                "language": "zh",
                "velocity": 117,
                "phonemes": [{"symbol": "i", "start_ms": 0, "duration_ms": 180, "is_vowel": True, "locked": True}],
                "pitch_curve": [{"offset_ms": 20, "cents": -35}, {"offset_ms": 120, "cents": 42}],
                "pitch_modulation": 1.35,
                "vibrato": {"start_ratio": 0.25, "depth_cents": 64, "frequency_hz": 5.8, "phase": 0.4, "attack_ratio": 0.2, "release_ratio": 0.3},
                "techniques": ["breathy"],
            })
            notes[1].update({"lyric": "好", "velocity": 71, "pitch_curve": [{"offset_ms": 10, "cents": 18}], "techniques": ["accent"]})
            update_response = httpx.put(f"{base}/api/projects/{project_id}", json=project, headers=loopback_auth_headers())
            assert update_response.status_code == 200, update_response.text

            page.reload(wait_until="networkidle")
            page.wait_for_selector(".piano-roll-canvas", timeout=5000)
            page.wait_for_timeout(600)
            box = page.locator(".piano-roll-canvas").bounding_box()
            assert box
            page.locator('button[title="Note Mover (V); select/move"]').click()
            page.mouse.move(box["x"] + 110, box["y"] + 270)
            page.mouse.down()
            page.mouse.move(box["x"] + 360, box["y"] + 340, steps=6)
            page.mouse.up()
            assert page.locator(".selection-count").inner_text() == "2 selected"
            page.keyboard.press("Control+c")
            copied_text = clipboard_text_when_ready(page, lambda payload: len(payload["notes"]) == 2)
            copied_payload = json.loads(copied_text)
            assert copied_payload["application"] == "bdf-studio"
            assert copied_payload["kind"] == "bdf-studio-piano-note-clipboard"
            assert copied_payload["version"] == 1
            first_payload = next(note for note in copied_payload["notes"] if note["lyric"] == "你")
            assert first_payload["velocity"] == 117
            assert first_payload["pitch_modulation"] == 1.35
            assert first_payload["vibrato"]["depth_cents"] == 64
            assert first_payload["pitch_curve"] == [{"offset_ms": 20, "cents": -35}, {"offset_ms": 120, "cents": 42}]
            assert first_payload["phonemes"][0]["is_vowel"] is True
            assert first_payload["techniques"] == ["breathy"]

            # System clipboard precedence: paste the valid external payload at the playhead.
            page.mouse.click(box["x"] + 650, box["y"] + 15)
            page.keyboard.press("Control+v")
            wait_project(base, project_id, lambda saved: len(saved["tracks"][0]["notes"]) == 4)
            saved = httpx.get(f"{base}/api/projects/{project_id}", headers=loopback_auth_headers()).json()
            pasted = sorted(saved["tracks"][0]["notes"], key=lambda note: note["start_ticks"])[-2:]
            copied_sources = sorted(copied_payload["notes"], key=lambda note: note["start_ticks"])
            source_min = copied_sources[0]["start_ticks"]
            paste_delta = pasted[0]["start_ticks"] - source_min
            assert paste_delta > 0
            assert [note["start_ticks"] - pasted[0]["start_ticks"] for note in pasted] == [note["start_ticks"] - copied_sources[0]["start_ticks"] for note in copied_sources]
            pasted_first = next(note for note in pasted if note["lyric"] == "你")
            assert pasted_first["id"] != first_payload["id"]
            assert pasted_first["velocity"] == 117
            assert pasted_first["vibrato"]["depth_cents"] == 64
            assert pasted_first["pitch_curve"] == first_payload["pitch_curve"]
            assert pasted_first["phonemes"] == first_payload["phonemes"]
            assert pasted_first["techniques"] == ["breathy"]

            # Toolbar paste remains available for a valid external-only payload after
            # browser-local/internal state is removed, rather than becoming a dead control.
            page.evaluate("() => window.localStorage.removeItem('bdf-studio-piano-note-clipboard-v1')")
            page.reload(wait_until="networkidle")
            page.wait_for_selector(".piano-roll-canvas", timeout=5000)
            page.wait_for_timeout(600)
            box = page.locator(".piano-roll-canvas").bounding_box()
            assert box
            page.evaluate("(text) => navigator.clipboard.writeText(text)", copied_text)
            page.mouse.click(box["x"] + 900, box["y"] + 15)
            toolbar_paste = open_clip_editor_actions(page).locator('[role="menuitem"]').filter(has=page.locator('span:text-is("Paste")')).filter(has=page.locator('.shortcut-hint:text-is("Ctrl+V")'))
            assert toolbar_paste.is_enabled()
            toolbar_paste.click()
            wait_project(base, project_id, lambda saved: len(saved["tracks"][0]["notes"]) == 6)
            assert page.locator(".selection-count").inner_text() == "2 selected"

            # Copy the external-pasted selection again so the following reload test
            # exercises the real browser-restored clipboard written by Copy.
            page.keyboard.press("Control+c")
            clipboard_text_when_ready(page, lambda payload: len(payload["notes"]) == 2)

            # Reload persistence plus unrelated-system-text fallback: the stored
            # BDF Studio note clipboard still pastes after reload.
            page.reload(wait_until="networkidle")
            page.wait_for_selector(".piano-roll-canvas", timeout=5000)
            page.wait_for_timeout(600)
            box = page.locator(".piano-roll-canvas").bounding_box()
            assert box
            page.evaluate("() => navigator.clipboard.writeText('unrelated clipboard text')")
            page.mouse.click(box["x"] + 820, box["y"] + 15)
            page.keyboard.press("Control+v")
            wait_project(base, project_id, lambda saved: len(saved["tracks"][0]["notes"]) == 8)

            # A malformed marked payload is a loud no-op rather than a silent mutation.
            before = httpx.get(f"{base}/api/projects/{project_id}", headers=loopback_auth_headers()).json()["tracks"][0]["notes"]
            page.evaluate("""() => navigator.clipboard.writeText(JSON.stringify({
              application: 'bdf-studio', kind: 'bdf-studio-piano-note-clipboard', version: 1,
              notes: [{start_ticks: 'corrupt'}]
            }))""")
            page.keyboard.press("Control+v")
            page.wait_for_selector(".split-error", timeout=3000)
            assert "invalid BDF Studio note data" in page.locator(".split-error").inner_text()
            after = httpx.get(f"{base}/api/projects/{project_id}", headers=loopback_auth_headers()).json()["tracks"][0]["notes"]
            assert after == before

            ARTIFACTS.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(ARTIFACTS / "01_piano_note_clipboard.png"), full_page=True)
            (ARTIFACTS / "results.json").write_text(json.dumps({
                "copied_notes": len(copied_payload["notes"]),
                "system_precedence_paste_count": 4,
                "external_only_toolbar_paste_count": 6,
                "reload_fallback_paste_count": 8,
                "malformed_payload_rejected": True,
                "preserved_expression": {"velocity": pasted_first["velocity"], "vibrato_depth": pasted_first["vibrato"]["depth_cents"], "techniques": pasted_first["techniques"]},
                "console_errors": errors,
            }, indent=2))
            assert not [error for error in errors if "favicon" not in error]
            context.close()
            browser.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=3)
        except subprocess.TimeoutExpired:
            server.kill()
