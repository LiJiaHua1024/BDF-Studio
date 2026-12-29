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
    loopback_auth_headers,
    open_midi_clip_actions,
)

ROOT = Path(__file__).resolve().parent.parent
ARTIFACTS = ROOT / "artifacts/e2e_screenshots/general_midi_clipboard_qa"


def wait_health(base: str):
    deadline = time.time() + 10
    while time.time() < deadline:
        try:
            if httpx.get(f"{base}/api/health", timeout=0.5, headers=loopback_auth_headers()).status_code == 200:
                return
        except Exception:
            time.sleep(0.1)
    raise RuntimeError("server did not start")


def clipboard_payload_when_ready(page, predicate=None, timeout=3):
    deadline = time.time() + timeout
    text = ""
    while time.time() < deadline:
        try:
            text = page.evaluate("() => navigator.clipboard.readText()")
            if "bdf-studio-general-midi-clipboard" in text:
                payload = json.loads(text)
                if predicate is None or predicate(payload):
                    return payload, text
        except Exception:
            pass
        time.sleep(0.1)
    raise AssertionError(f"expected General MIDI clipboard payload not written: {text[:160]}")


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_general_midi_clipboard_system_reload_and_validation_browser(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(tmp_path / "data")
    env["BDF_STUDIO_PORT"] = "8846"
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = "http://127.0.0.1:8846"
    try:
        wait_health(base)
        project = httpx.post(f"{base}/api/projects", json={"title": "General MIDI clipboard QA"}, headers=loopback_auth_headers()).json()
        track = httpx.post(f"{base}/api/projects/{project['id']}/midi-tracks", json={"name": "Keys"}, headers=loopback_auth_headers()).json()["track"]
        clip = httpx.post(f"{base}/api/projects/{project['id']}/midi-clips", json={"track_id": track["id"], "start_ticks": 0, "duration_ticks": 1920, "name": "Theme"}, headers=loopback_auth_headers()).json()["clip"]
        source_notes = [
            {"start_ticks": 0, "duration_ticks": 240, "pitch": 64, "velocity": 90, "articulation": "legato"},
            {"start_ticks": 240, "duration_ticks": 240, "pitch": 62, "velocity": 96, "articulation": "pizzicato"},
        ]
        assert httpx.put(f"{base}/api/projects/{project['id']}/midi-clips/{clip['id']}/notes", json={"notes": source_notes}, headers=loopback_auth_headers()).status_code == 200
        assert httpx.put(f"{base}/api/projects/{project['id']}/midi-clips/{clip['id']}/controllers/cc64", json={"points": [{"tick": 120, "value": 20}, {"tick": 240, "value": 90}, {"tick": 360, "value": 40}]}, headers=loopback_auth_headers()).status_code == 200

        def state_clip():
            state = httpx.get(f"{base}/api/projects/{project['id']}", headers=loopback_auth_headers()).json()
            return next(item for item in state["tracks"] if item["id"] == track["id"])["midi_clips"][0]

        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            context = browser.new_context(viewport={"width": 1400, "height": 900}, permissions=["clipboard-read", "clipboard-write"])
            page = context.new_page()
            errors = []
            page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
            page.goto(f"{base}/?qa=general-midi-clipboard", wait_until="networkidle")
            page.wait_for_timeout(650)
            page.locator(f'[data-track-id="{track["id"]}"] .track-name').click()
            page.wait_for_selector(".general-midi-editor", timeout=5000)
            page.get_by_role("button", name="Mover", exact=True).click()
            page.wait_for_timeout(250)
            editor = page.locator(".general-midi-canvas-wrap canvas")
            ebox = editor.bounding_box()
            assert ebox
            key_width = 74
            px_per_beat = 112
            ppq = 480
            ruler_height = 26

            def editor_x(local_tick):
                return ebox["x"] + key_width + (local_tick / ppq) * px_per_beat

            def note_y(pitch):
                rows = max(6, int((ebox["height"] - 78 - ruler_height) // 12))
                top_pitch = 84 if 62 >= 84 - rows + 1 and 64 <= 84 else 84
                return ebox["y"] + ruler_height + (top_pitch - pitch) * 12 + 6

            # Copy two notes and verify the versioned system payload preserves exact
            # General MIDI geometry, velocity, and articulation.
            page.mouse.move(editor_x(2), note_y(64) - 12)
            page.mouse.down()
            page.mouse.move(editor_x(470), note_y(62) + 12, steps=6)
            page.mouse.up()
            page.wait_for_timeout(250)
            page.keyboard.press("Control+c")
            note_payload, note_text = clipboard_payload_when_ready(page, lambda payload: payload.get("focus") == "note" and payload.get("note"))
            assert note_payload["application"] == "bdf-studio"
            assert note_payload["kind"] == "bdf-studio-general-midi-clipboard"
            assert note_payload["version"] == 1
            assert note_payload["note"]["spanTicks"] == 480
            assert [(item["start"], item["duration"], item["pitch"], item["velocity"], item["articulation"]) for item in note_payload["note"]["notes"]] == [
                (0, 240, 64, 90, "legato"),
                (240, 240, 62, 96, "pizzicato"),
            ]

            # Unrelated system text falls back to the internal note clipboard.
            page.evaluate("() => navigator.clipboard.writeText('unrelated clipboard text')")
            page.mouse.click(editor_x(960), ebox["y"] + 9)
            page.keyboard.press("Control+v")
            deadline = time.time() + 5
            while time.time() < deadline and len(state_clip()["notes"]) != 4:
                time.sleep(0.12)
            assert len(state_clip()["notes"]) == 4
            pasted_notes = sorted((note for note in state_clip()["notes"] if note["start_ticks"] >= 960), key=lambda note: note["start_ticks"])
            assert [(note["start_ticks"], note["pitch"], note["velocity"], note.get("articulation")) for note in pasted_notes] == [
                (960, 64, 90, "legato"),
                (1200, 62, 96, "pizzicato"),
            ]

            # Controller marquee copy replaces clipboard focus while preserving the
            # compound note/controller clipboard state and exact CC values.
            page.locator('select[aria-label="MIDI controller lane"]').select_option("other")
            assert page.locator('input[aria-label="Other MIDI CC"]').input_value() == "64"
            page.wait_for_timeout(180)
            editor = page.locator(".general-midi-canvas-wrap canvas")
            ebox = editor.bounding_box()
            assert ebox
            ebox["y"] + ebox["height"] - 32
            page.mouse.move(editor_x(120) - 12, ebox["y"] + ebox["height"] - 75)
            page.mouse.down()
            page.mouse.move(editor_x(360) + 12, ebox["y"] + ebox["height"] - 4, steps=6)
            page.mouse.up()
            page.wait_for_timeout(250)
            page.keyboard.press("Control+c")
            controller_payload, controller_text = clipboard_payload_when_ready(page, lambda payload: payload.get("focus") == "controller" and payload.get("controller"))
            assert controller_payload["controller"]["key"] == "cc64"
            assert controller_payload["controller"]["spanTicks"] == 240
            assert [(point["tick"], point["value"]) for point in controller_payload["controller"]["points"]] == [(0, 20), (120, 90), (240, 40)]
            assert controller_payload["note"]["spanTicks"] == 480

            # A valid external controller payload wins and replaces only the target span.
            external = json.loads(controller_text)
            external["controller"].pop("layers", None)  # exercise the backward-compatible single-lane schema explicitly
            external["controller"]["points"] = [{"tick": 0, "value": 10}, {"tick": 120, "value": 100}, {"tick": 240, "value": 30}]
            external_text = json.dumps(external)
            page.evaluate("(text) => navigator.clipboard.writeText(text)", external_text)
            page.mouse.click(editor_x(720), ebox["y"] + 9)
            page.keyboard.press("Control+v")
            deadline = time.time() + 5
            while time.time() < deadline and len(state_clip().get("controller_curves", {}).get("cc64", [])) != 6:
                time.sleep(0.12)
            cc_points = sorted(state_clip()["controller_curves"]["cc64"], key=lambda point: point["tick"])
            assert len(cc_points) == 6
            assert [(point["tick"], point["value"]) for point in cc_points[3:]] == [(720, 10), (840, 100), (960, 30)]
            assert len({point["id"] for point in cc_points}) == 6

            # Reload restores the compound clipboard; unrelated text falls back to it.
            page.reload(wait_until="networkidle")
            page.wait_for_timeout(800)
            page.locator(f'[data-track-id="{track["id"]}"] .track-name').click()
            page.wait_for_selector(".general-midi-editor", timeout=5000)
            editor = page.locator(".general-midi-canvas-wrap canvas")
            ebox = editor.bounding_box()
            assert ebox
            page.evaluate("() => navigator.clipboard.writeText('plain external text')")
            page.mouse.click(editor_x(1440), ebox["y"] + 9)
            open_midi_clip_actions(page).get_by_role("menuitem", name="Paste notes").click()
            deadline = time.time() + 5
            while time.time() < deadline and len(state_clip()["notes"]) != 6:
                time.sleep(0.12)
            assert len(state_clip()["notes"]) == 6
            reloaded_paste = sorted((note for note in state_clip()["notes"] if note["start_ticks"] >= 1440), key=lambda note: note["start_ticks"])
            assert [(note["start_ticks"], note["pitch"]) for note in reloaded_paste] == [(1440, 64), (1680, 62)]

            # Malformed marked payloads are loud no-ops.
            before_notes = state_clip()["notes"]
            page.evaluate("""() => navigator.clipboard.writeText(JSON.stringify({
              application: 'bdf-studio', kind: 'bdf-studio-general-midi-clipboard', version: 1,
              focus: 'note', note: {spanTicks: 'corrupt', notes: []}, controller: null
            }))""")
            # The single-column actions menu overlaps the arrangement; bring the pointer back over
            # an empty part of the editor so the editor (not the arrangement) owns the paste.
            page.mouse.move(ebox["x"] + ebox["width"] - 40, ebox["y"] + 60)
            page.keyboard.press("Control+v")
            page.wait_for_selector(".midi-clipboard-error", timeout=3000)
            assert "invalid BDF Studio MIDI data" in page.locator(".midi-clipboard-error").inner_text()
            assert state_clip()["notes"] == before_notes

            # The editor context menu exposes the same asynchronous external-clipboard
            # paste controls rather than suppressing right-click into a dead surface.
            context_payload = {
                "application": "bdf-studio",
                "kind": "bdf-studio-general-midi-clipboard",
                "version": 1,
                "focus": "note",
                "note": {"spanTicks": 240, "notes": [{"start": 0, "duration": 240, "pitch": 67, "velocity": 88, "articulation": "tremolo"}]},
                "controller": None,
            }
            page.evaluate("(text) => navigator.clipboard.writeText(text)", json.dumps(context_payload))
            page.mouse.click(editor_x(480), ebox["y"] + 9)
            page.mouse.click(editor_x(480), ebox["y"] + 60, button="right")
            menu = page.locator(".general-midi-context-menu")
            assert menu.is_visible()
            before_context_count = len(state_clip()["notes"])
            menu.get_by_role("button", name="Paste notes at playhead").click()
            deadline = time.time() + 5
            while time.time() < deadline and len(state_clip()["notes"]) != before_context_count + 1:
                time.sleep(0.12)
            context_note = next(note for note in state_clip()["notes"] if note["pitch"] == 67 and note["velocity"] == 88)
            assert (context_note["duration_ticks"], context_note["velocity"], context_note.get("articulation")) == (240, 88, "tremolo")

            ARTIFACTS.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(ARTIFACTS / "01_general_midi_clipboard.png"), full_page=True)
            (ARTIFACTS / "results.json").write_text(json.dumps({
                "note_payload_span": note_payload["note"]["spanTicks"],
                "controller_payload_key": controller_payload["controller"]["key"],
                "external_controller_values": [point["value"] for point in cc_points[3:]],
                "reload_note_fallback_count": len(state_clip()["notes"]),
                "malformed_rejected": True,
                "console_errors": errors,
            }, indent=2))
            assert not [error for error in errors if "favicon" not in error]
            context.close()
            browser.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=5)
        except subprocess.TimeoutExpired:
            server.kill()
