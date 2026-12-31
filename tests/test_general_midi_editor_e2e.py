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
ARTIFACTS = ROOT / "artifacts/e2e_screenshots/general_midi_qa"


def wait_health(base: str):
    deadline = time.time() + 10
    while time.time() < deadline:
        try:
            if httpx.get(f"{base}/api/health", timeout=0.5, headers=loopback_auth_headers()).status_code == 200:
                return
        except Exception:
            time.sleep(0.1)
    raise RuntimeError("server did not start")


def wait_for_midi_track(page, base: str, project_id: str, predicate, timeout_ms: int = 3500):
    deadline = time.monotonic() + (timeout_ms / 1000.0)
    state = None
    midi_track = None
    while True:
        state = httpx.get(f"{base}/api/projects/{project_id}", headers=loopback_auth_headers()).json()
        midi_track = next((track for track in state["tracks"] if track["type"] == "midi"), None)
        if midi_track is not None and predicate(midi_track):
            return state, midi_track
        if time.monotonic() >= deadline:
            return state, midi_track
        page.wait_for_timeout(100)


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_general_midi_clip_editor_browser_slice(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(tmp_path / "data")
    env["BDF_STUDIO_PORT"] = "8807"
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = "http://127.0.0.1:8807"
    try:
        wait_health(base)
        project = httpx.post(f"{base}/api/projects", json={"title": "General MIDI QA"}, headers=loopback_auth_headers()).json()
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            context = browser.new_context(viewport={"width": 1400, "height": 900}, locale="en-US", permissions=["clipboard-read", "clipboard-write"])
            page = context.new_page()
            errors = []
            page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
            page.add_init_script("""
              window.__bdfStudioOscillators = 0;
              const originalCreate = AudioContext.prototype.createOscillator;
              AudioContext.prototype.createOscillator = function() {
                window.__bdfStudioOscillators += 1;
                return originalCreate.call(this);
              };
            """)
            page.goto(base, wait_until="networkidle")
            page.get_by_label("Add MIDI track", exact=True).click()
            page.wait_for_timeout(450)
            arrangement = page.locator(".arrangement-content canvas")
            box = arrangement.bounding_box()
            assert box
            # Double-click empty MIDI lane: ACE-style clip creation.
            x = box["x"] + 126
            y = box["y"] + 110
            page.mouse.dblclick(x, y)
            state, midi_track = wait_for_midi_track(page, base, project["id"], lambda track: len(track["midi_clips"]) == 1)
            assert midi_track is not None
            assert len(midi_track["midi_clips"]) == 1
            page.wait_for_selector(".general-midi-editor")
            instrument_select = page.locator('.general-midi-editor select[aria-label="Instrument"]')
            assert instrument_select.input_value() == "0"
            assert instrument_select.locator("option:checked").inner_text() == "Acoustic Grand Piano"

            editor = page.locator(".general-midi-canvas-wrap canvas")
            ebox = editor.bounding_box()
            assert ebox
            # Brush creation at two pitches at the same time proves General MIDI polyphony is not vocal-monophonic corruption.
            page.get_by_role("button", name="Brush", exact=True).click()
            nx = ebox["x"] + 166
            page.mouse.click(nx, ebox["y"] + 92)
            wait_for_midi_track(page, base, project["id"], lambda track: len(track["midi_clips"][0]["notes"]) == 1)
            page.mouse.click(nx, ebox["y"] + 140)
            state, midi_track = wait_for_midi_track(page, base, project["id"], lambda track: len(track["midi_clips"][0]["notes"]) == 2)
            assert midi_track is not None
            clip = midi_track["midi_clips"][0]
            assert len(clip["notes"]) == 2
            assert len({note["start_ticks"] for note in clip["notes"]}) == 1
            assert len({note["pitch"] for note in clip["notes"]}) == 2

            # Note audition is a real editor preview tone with a truthful persistent toggle;
            # it is a simple reference tone, not a claim of proprietary ACE instrument audio.
            auditioned = page.evaluate("window.__bdfStudioOscillators")
            assert auditioned >= 2
            audition_toggle = page.get_by_role("button", name="Toggle note audition preview", exact=True)
            audition_toggle.click()
            page.wait_for_timeout(120)
            page.mouse.click(nx, ebox["y"] + 92)
            page.wait_for_timeout(250)
            assert page.evaluate("window.__bdfStudioOscillators") == auditioned
            audition_toggle.click()
            page.wait_for_timeout(120)
            page.mouse.click(nx, ebox["y"] + 92)
            page.wait_for_timeout(250)
            assert page.evaluate("window.__bdfStudioOscillators") > auditioned

            # Controller lane: double-click adds a pitch-bend anchor and dragging it edits
            # real clip-local curve data; pencil drawing creates continuous sustain-CC anchors.
            page.locator('select[aria-label="MIDI controller lane"]').select_option("pitch_bend")
            page.get_by_role("button", name="Mover", exact=True).click()
            page.wait_for_timeout(150)
            editor = page.locator(".general-midi-canvas-wrap canvas")
            ebox = editor.bounding_box()
            assert ebox
            lane_y = ebox["y"] + ebox["height"] - 32
            page.mouse.dblclick(ebox["x"] + 236, lane_y)
            state, midi_track = wait_for_midi_track(
                page, base, project["id"],
                lambda track: len((track["midi_clips"][0].get("controller_curves") or {}).get("pitch_bend", [])) == 1,
            )
            clip = midi_track["midi_clips"][0]
            assert len(clip["controller_curves"]["pitch_bend"]) == 1
            original_bend = clip["controller_curves"]["pitch_bend"][0]["value"]
            page.mouse.move(ebox["x"] + 236, lane_y)
            page.mouse.down()
            page.mouse.move(ebox["x"] + 276, lane_y - 18, steps=4)
            page.mouse.up()
            state, midi_track = wait_for_midi_track(
                page, base, project["id"],
                lambda track: (track["midi_clips"][0].get("controller_curves") or {}).get("pitch_bend", [{}])[0].get("value", original_bend) > original_bend,
            )
            clip = midi_track["midi_clips"][0]
            moved_bend = clip["controller_curves"]["pitch_bend"][0]
            assert moved_bend["value"] > original_bend
            assert moved_bend["tick"] > 0

            page.locator('select[aria-label="MIDI controller lane"]').select_option("other")
            assert page.locator('input[aria-label="Other MIDI CC"]').input_value() == "64"
            page.wait_for_timeout(150)
            editor = page.locator(".general-midi-canvas-wrap canvas")
            ebox = editor.bounding_box()
            assert ebox
            lane_y = ebox["y"] + ebox["height"] - 32
            page.get_by_role("button", name="Brush", exact=True).click()
            page.mouse.move(ebox["x"] + 196, lane_y)
            page.mouse.down()
            page.mouse.move(ebox["x"] + 346, lane_y - 22, steps=8)
            page.mouse.up()
            state, midi_track = wait_for_midi_track(
                page, base, project["id"],
                lambda track: len((track["midi_clips"][0].get("controller_curves") or {}).get("cc64", [])) >= 2,
            )
            clip = midi_track["midi_clips"][0]
            assert len(clip["controller_curves"]["cc64"]) >= 2
            assert max(point["value"] for point in clip["controller_curves"]["cc64"]) > min(point["value"] for point in clip["controller_curves"]["cc64"])

            # Normalize the continuously drawn line to three sparse, known anchors through
            # the existing backend controller atom. This keeps the clipboard assertions
            # independent of pencil sampling density while still exercising real persistence.
            response = httpx.put(
                f"{base}/api/projects/{project['id']}/midi-clips/{clip['id']}/controllers/cc64",
                json={"points": [
                    {"tick": 120, "value": 20},
                    {"tick": 240, "value": 90},
                    {"tick": 360, "value": 40},
                ]}, headers=loopback_auth_headers()
            )
            assert response.status_code == 200, response.text
            page.wait_for_timeout(350)

            # Select-tool marquee copies controller anchors as a clipboard range. Paste is
            # playhead-based, preserves relative spacing, uses fresh IDs, and replacing the
            # same target span does not accumulate duplicate anchors.
            page.get_by_role("button", name="Mover", exact=True).click()
            clip_start = clip["start_ticks"]
            ppq = state.get("ppq", 480)
            px_per_beat = 112
            key_width = 74
            def editor_x(local_tick):
                return ebox["x"] + key_width + ((clip_start + local_tick) / ppq) * px_per_beat
            page.mouse.move(editor_x(120) - 12, ebox["y"] + ebox["height"] - 75)
            page.mouse.down()
            page.mouse.move(editor_x(360) + 12, ebox["y"] + ebox["height"] - 4, steps=6)
            page.mouse.up()
            page.wait_for_timeout(250)
            copy_button = open_midi_clip_actions(page).get_by_role("menuitem", name="Copy anchors")
            assert copy_button.is_enabled()
            page.keyboard.press("Escape")
            page.wait_for_timeout(120)
            state = httpx.get(f"{base}/api/projects/{project['id']}", headers=loopback_auth_headers()).json()
            clip = next(track for track in state["tracks"] if track["type"] == "midi")["midi_clips"][0]
            initial_cc = sorted(clip["controller_curves"]["cc64"], key=lambda point: point["tick"])
            initial_count = len(initial_cc)
            assert initial_count == 3

            # Dragging one anchor in a multi-selection moves the whole controller-anchor
            # group with shared time/value deltas while preserving relative spacing.
            lane_top = ebox["y"] + ebox["height"] - 71
            lane_bottom = ebox["y"] + ebox["height"] - 8
            anchor_y = lane_bottom - (90 / 127) * (lane_bottom - lane_top)

            # Edge clamps are group-aware: they clamp the shared delta instead of
            # collapsing every anchor independently onto the boundary.
            page.mouse.move(editor_x(240), anchor_y)
            page.mouse.down()
            page.mouse.move(editor_x(240) - 300, anchor_y, steps=5)
            page.mouse.up()
            clamped_cc = []
            for _ in range(30):
                state = httpx.get(f"{base}/api/projects/{project['id']}", headers=loopback_auth_headers()).json()
                clip = next(track for track in state["tracks"] if track["type"] == "midi")["midi_clips"][0]
                clamped_cc = sorted(clip["controller_curves"]["cc64"], key=lambda point: point["tick"])
                if [(point["tick"], point["value"]) for point in clamped_cc] == [(0, 20), (120, 90), (240, 40)]:
                    break
                page.wait_for_timeout(100)
            assert [(point["tick"], point["value"]) for point in clamped_cc] == [(0, 20), (120, 90), (240, 40)]
            page.keyboard.press("Control+z")
            for _ in range(30):
                state = httpx.get(f"{base}/api/projects/{project['id']}", headers=loopback_auth_headers()).json()
                clip = next(track for track in state["tracks"] if track["type"] == "midi")["midi_clips"][0]
                if [(point["tick"], point["value"]) for point in sorted(clip["controller_curves"]["cc64"], key=lambda p: p["tick"])] == [(120, 20), (240, 90), (360, 40)]:
                    break
                page.wait_for_timeout(100)

            page.mouse.move(editor_x(240), anchor_y)
            page.mouse.down()
            page.mouse.move(editor_x(240), anchor_y - 200, steps=5)
            page.mouse.up()
            for _ in range(30):
                state = httpx.get(f"{base}/api/projects/{project['id']}", headers=loopback_auth_headers()).json()
                clip = next(track for track in state["tracks"] if track["type"] == "midi")["midi_clips"][0]
                clamped_cc = sorted(clip["controller_curves"]["cc64"], key=lambda point: point["tick"])
                if [(point["tick"], point["value"]) for point in clamped_cc] == [(120, 57), (240, 127), (360, 77)]:
                    break
                page.wait_for_timeout(100)
            assert [(point["tick"], point["value"]) for point in clamped_cc] == [(120, 57), (240, 127), (360, 77)]
            page.keyboard.press("Control+z")
            for _ in range(30):
                state = httpx.get(f"{base}/api/projects/{project['id']}", headers=loopback_auth_headers()).json()
                clip = next(track for track in state["tracks"] if track["type"] == "midi")["midi_clips"][0]
                if [(point["tick"], point["value"]) for point in sorted(clip["controller_curves"]["cc64"], key=lambda p: p["tick"])] == [(120, 20), (240, 90), (360, 40)]:
                    break
                page.wait_for_timeout(100)
            page.mouse.move(editor_x(240), anchor_y)
            page.mouse.down()
            page.mouse.move(editor_x(240) + 12, anchor_y - 10, steps=4)
            page.mouse.up()
            dragged_cc = []
            for _ in range(30):
                state = httpx.get(f"{base}/api/projects/{project['id']}", headers=loopback_auth_headers()).json()
                clip = next(track for track in state["tracks"] if track["type"] == "midi")["midi_clips"][0]
                dragged_cc = sorted(clip["controller_curves"]["cc64"], key=lambda point: point["tick"])
                if len(dragged_cc) == 3 and dragged_cc[0]["tick"] > 120 and dragged_cc[0]["value"] > 20:
                    break
                page.wait_for_timeout(100)
            assert len(dragged_cc) == 3
            tick_deltas = [after["tick"] - before["tick"] for before, after in zip(initial_cc, dragged_cc, strict=False)]
            value_deltas = [after["value"] - before["value"] for before, after in zip(initial_cc, dragged_cc, strict=False)]
            assert len(set(tick_deltas)) == 1 and tick_deltas[0] > 0
            assert len(set(value_deltas)) == 1 and value_deltas[0] > 0
            assert [b["tick"] - a["tick"] for a, b in zip(dragged_cc, dragged_cc[1:], strict=False)] == [120, 120]
            assert [b["value"] - a["value"] for a, b in zip(dragged_cc, dragged_cc[1:], strict=False)] == [70, -50]
            page.keyboard.press("Control+z")
            restored_cc = []
            for _ in range(30):
                state = httpx.get(f"{base}/api/projects/{project['id']}", headers=loopback_auth_headers()).json()
                clip = next(track for track in state["tracks"] if track["type"] == "midi")["midi_clips"][0]
                restored_cc = sorted(clip["controller_curves"]["cc64"], key=lambda point: point["tick"])
                if [(point["tick"], point["value"]) for point in restored_cc] == [(120, 20), (240, 90), (360, 40)]:
                    break
                page.wait_for_timeout(100)
            assert [(point["tick"], point["value"]) for point in restored_cc] == [(120, 20), (240, 90), (360, 40)]

            open_midi_clip_actions(page)
            copy_button.click()
            page.wait_for_timeout(180)

            # Put the playhead later inside the same clip through the editor ruler.
            page.mouse.click(editor_x(720), ebox["y"] + 9)
            page.wait_for_timeout(220)
            paste_button = open_midi_clip_actions(page).get_by_role("menuitem", name="Paste anchors")
            assert paste_button.is_enabled(), paste_button.get_attribute("title")
            paste_button.click()
            state, midi_track = wait_for_midi_track(
                page, base, project["id"],
                lambda track: len((track["midi_clips"][0].get("controller_curves") or {}).get("cc64", [])) == initial_count + 3,
            )
            clip = midi_track["midi_clips"][0]
            pasted_cc = sorted(clip["controller_curves"]["cc64"], key=lambda point: point["tick"])
            assert len(pasted_cc) == initial_count + 3
            assert len({point["id"] for point in pasted_cc}) == len(pasted_cc)
            source_ids = {point["id"] for point in initial_cc}
            new_points = [point for point in pasted_cc if point["id"] not in source_ids]
            copied_source = initial_cc[:len(new_points)]
            assert len(new_points) == 3
            source_offsets = [point["tick"] - copied_source[0]["tick"] for point in copied_source]
            pasted_offsets = [point["tick"] - new_points[0]["tick"] for point in new_points]
            assert pasted_offsets == source_offsets
            assert [point["value"] for point in new_points] == [point["value"] for point in copied_source]
            assert new_points[0]["tick"] == 720
            ARTIFACTS.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(ARTIFACTS / "02_controller_anchor_paste.png"), full_page=True)

            page.keyboard.press("Control+z")
            state, midi_track = wait_for_midi_track(
                page, base, project["id"],
                lambda track: len((track["midi_clips"][0].get("controller_curves") or {}).get("cc64", [])) == initial_count,
            )
            clip = midi_track["midi_clips"][0]
            assert len(clip["controller_curves"]["cc64"]) == initial_count
            page.keyboard.press("Control+y")
            state, midi_track = wait_for_midi_track(
                page, base, project["id"],
                lambda track: len((track["midi_clips"][0].get("controller_curves") or {}).get("cc64", [])) == initial_count + 3,
            )
            clip = midi_track["midi_clips"][0]
            assert len(clip["controller_curves"]["cc64"]) == initial_count + 3

            open_midi_clip_actions(page).get_by_role("menuitem", name="Paste anchors").click()
            page.wait_for_timeout(650)
            state, midi_track = wait_for_midi_track(
                page, base, project["id"],
                lambda track: len((track["midi_clips"][0].get("controller_curves") or {}).get("cc64", [])) == initial_count + 3,
            )
            clip = midi_track["midi_clips"][0]
            assert len(clip["controller_curves"]["cc64"]) == initial_count + 3

            # The pasted anchors remain selected; Delete removes them as one undoable edit.
            page.keyboard.press("Delete")
            state, midi_track = wait_for_midi_track(
                page, base, project["id"],
                lambda track: len((track["midi_clips"][0].get("controller_curves") or {}).get("cc64", [])) == initial_count,
            )
            clip = midi_track["midi_clips"][0]
            assert len(clip["controller_curves"]["cc64"]) == initial_count
            page.keyboard.press("Control+z")
            state, midi_track = wait_for_midi_track(
                page, base, project["id"],
                lambda track: len((track["midi_clips"][0].get("controller_curves") or {}).get("cc64", [])) == initial_count + 3,
            )
            clip = midi_track["midi_clips"][0]
            assert len(clip["controller_curves"]["cc64"]) == initial_count + 3
            page.reload(wait_until="networkidle")
            page.wait_for_timeout(900)
            state = httpx.get(f"{base}/api/projects/{project['id']}", headers=loopback_auth_headers()).json()
            clip = next(track for track in state["tracks"] if track["type"] == "midi")["midi_clips"][0]
            assert len(clip["controller_curves"]["cc64"]) == initial_count + 3

            # Re-open the clip editor after reload for the remaining workflow checks.
            arrangement = page.locator(".arrangement-content canvas")
            box = arrangement.bounding_box()
            assert box
            arrangement_x = box["x"] + (clip["start_ticks"] / state.get("ppq", 480)) * 112 + 20
            page.mouse.dblclick(arrangement_x, box["y"] + 110)
            page.wait_for_selector(".general-midi-editor")
            editor = page.locator(".general-midi-canvas-wrap canvas")
            ebox = editor.bounding_box()
            assert ebox
            lane_y = ebox["y"] + ebox["height"] - 32
            page.locator('select[aria-label="MIDI controller lane"]').select_option("other")
            page.wait_for_timeout(250)
            page.screenshot(path=str(ARTIFACTS / "03_controller_anchor_paste_reloaded.png"), full_page=True)

            # Rename/disable controls are real project edits rather than dead UI.
            page.locator('.v2-clip-title-btn strong').dblclick()
            name_input = page.locator('input[aria-label="MIDI clip name"]')
            name_input.fill("QA Riff")
            name_input.press("Enter")
            open_midi_clip_actions(page).get_by_text("Disable", exact=True).click()
            state, midi_track = wait_for_midi_track(
                page, base, project["id"],
                lambda track: track["midi_clips"][0].get("name") == "QA Riff" and track["midi_clips"][0].get("disabled") is True,
            )
            clip = midi_track["midi_clips"][0]
            assert clip["name"] == "QA Riff"
            assert clip["disabled"] is True
            open_midi_clip_actions(page).get_by_text("Enable", exact=True).click()
            wait_for_midi_track(
                page, base, project["id"],
                lambda track: track["midi_clips"][0].get("disabled") is False,
            )

            # Space playback schedules transparent polyphonic oscillator audition for the two simultaneous notes.
            before = page.evaluate("window.__bdfStudioOscillators")
            page.keyboard.press(" ")
            page.wait_for_timeout(1200)
            after = page.evaluate("window.__bdfStudioOscillators")
            assert after - before >= 4
            page.keyboard.press(" ")

            # Documented ACE Ctrl/⌘+E clip split works in the MIDI editor at the clicked ruler position.
            initial_clip = next(track for track in httpx.get(f"{base}/api/projects/{project['id']}", headers=loopback_auth_headers()).json()["tracks"] if track["type"] == "midi")["midi_clips"][0]
            initial_start = initial_clip["start_ticks"]
            initial_end = initial_clip["start_ticks"] + initial_clip["duration_ticks"]
            page.mouse.click(box["x"] + 226, box["y"] + 10)
            page.wait_for_timeout(180)
            page.keyboard.press("Control+e")
            state, midi_track = wait_for_midi_track(page, base, project["id"], lambda track: len(track["midi_clips"]) == 2)
            clips = midi_track["midi_clips"]
            assert len(clips) == 2
            ordered = sorted(clips, key=lambda item: item["start_ticks"])
            assert ordered[0]["start_ticks"] == initial_start
            split_start = ordered[1]["start_ticks"]
            assert initial_start < split_start < initial_end
            assert ordered[0]["start_ticks"] + ordered[0]["duration_ticks"] == split_start
            assert split_start + ordered[1]["duration_ticks"] == initial_end
            assert any((item.get("controller_curves") or {}).get("pitch_bend") for item in ordered)
            assert any((item.get("controller_curves") or {}).get("cc64") for item in ordered)
            # The toolbar duplicate control performs a real deep copy after the visible clip end.
            open_midi_clip_actions(page).get_by_text("Dup clip", exact=True).click()
            clips = []
            for _ in range(30):
                state = httpx.get(f"{base}/api/projects/{project['id']}", headers=loopback_auth_headers()).json()
                clips = next(track for track in state["tracks"] if track["type"] == "midi")["midi_clips"]
                if len(clips) == 3:
                    break
                page.wait_for_timeout(100)
            assert len(clips) == 3
            assert len({item["id"] for item in clips}) == 3
            ARTIFACTS.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(ARTIFACTS / "01_general_midi_editor.png"), full_page=True)
            assert errors == []
            browser.close()
    finally:
        server.kill()
        server.wait(timeout=5)

@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_general_midi_simultaneous_controller_lanes_browser(tmp_path):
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
        project = httpx.post(f"{base}/api/projects", json={"title": "MIDI multi lane QA"}, headers=loopback_auth_headers()).json()
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            context = browser.new_context(viewport={"width": 1400, "height": 900}, locale="en-US", permissions=["clipboard-read", "clipboard-write"])
            page = context.new_page()
            errors = []
            page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
            page.goto(base, wait_until="networkidle")
            page.get_by_label("Add MIDI track", exact=True).click()
            page.wait_for_timeout(350)
            arrangement = page.locator(".arrangement-content canvas")
            box = arrangement.bounding_box()
            assert box
            page.mouse.dblclick(box["x"] + 126, box["y"] + 110)
            page.wait_for_selector(".general-midi-editor")
            page.get_by_role("button", name="Mover", exact=True).click()
            editor = page.locator(".general-midi-canvas-wrap canvas")
            ebox = editor.bounding_box()
            assert ebox

            open_midi_clip_actions(page).get_by_role("menuitem", name="Add lane").click()
            page.wait_for_timeout(250)
            editor = page.locator(".general-midi-canvas-wrap canvas")
            ebox = editor.bounding_box()
            assert ebox
            bottom_y = ebox["y"] + ebox["height"] - 39
            top_y = ebox["y"] + ebox["height"] - 117
            assert page.locator('select[aria-label="MIDI controller lane"]').input_value() == "pitch_bend"
            page.mouse.dblclick(ebox["x"] + 256, bottom_y)
            wait_for_midi_track(
                page, base, project["id"],
                lambda track: len((track["midi_clips"][0].get("controller_curves") or {}).get("pitch_bend", [])) == 1,
            )

            page.mouse.click(ebox["x"] + 356, top_y)
            page.wait_for_timeout(180)
            assert page.locator('select[aria-label="MIDI controller lane"]').input_value() == "velocity"
            page.locator('select[aria-label="MIDI controller lane"]').select_option("other")
            assert page.locator('input[aria-label="Other MIDI CC"]').input_value() == "64"
            page.mouse.dblclick(ebox["x"] + 316, top_y)
            state, midi_track = wait_for_midi_track(
                page, base, project["id"],
                lambda track: len((track["midi_clips"][0].get("controller_curves") or {}).get("pitch_bend", [])) == 1
                and len((track["midi_clips"][0].get("controller_curves") or {}).get("cc64", [])) == 1,
            )
            clip = midi_track["midi_clips"][0]
            assert len((clip.get("controller_curves") or {}).get("pitch_bend", [])) == 1
            assert len((clip.get("controller_curves") or {}).get("cc64", [])) == 1
            bend_before = clip["controller_curves"]["pitch_bend"][0]
            cc_before = clip["controller_curves"]["cc64"][0]

            # Dragging in the bottom pitch-bend lane edits only that lane even though CC64 remains visible.
            page.mouse.click(ebox["x"] + 356, bottom_y)
            page.wait_for_timeout(120)
            assert page.locator('select[aria-label="MIDI controller lane"]').input_value() == "pitch_bend"
            page.mouse.move(ebox["x"] + 256, bottom_y)
            page.mouse.down()
            page.mouse.move(ebox["x"] + 291, bottom_y - 8, steps=4)
            page.mouse.up()
            state, midi_track = wait_for_midi_track(
                page, base, project["id"],
                lambda track: (track["midi_clips"][0].get("controller_curves") or {}).get("pitch_bend", [{}])[0].get("tick", bend_before["tick"]) > bend_before["tick"],
            )
            clip = midi_track["midi_clips"][0]
            bend_after = clip["controller_curves"]["pitch_bend"][0]
            cc_after = clip["controller_curves"]["cc64"][0]
            assert bend_after["tick"] > bend_before["tick"]
            assert (cc_after["tick"], cc_after["value"]) == (cc_before["tick"], cc_before["value"])

            # Dragging in the top CC64 lane activates that lane and edits only CC64.
            page.mouse.click(ebox["x"] + 356, top_y)
            page.wait_for_timeout(120)
            assert page.locator('select[aria-label="MIDI controller lane"]').input_value() == "other"
            page.mouse.move(ebox["x"] + 316, top_y)
            page.mouse.down()
            page.mouse.move(ebox["x"] + 294, top_y + 7, steps=4)
            page.mouse.up()
            state, midi_track = wait_for_midi_track(
                page, base, project["id"],
                lambda track: (track["midi_clips"][0].get("controller_curves") or {}).get("cc64", [{}])[0].get("tick", cc_before["tick"]) < cc_before["tick"],
            )
            clip = midi_track["midi_clips"][0]
            bend_after2 = clip["controller_curves"]["pitch_bend"][0]
            cc_after2 = clip["controller_curves"]["cc64"][0]
            assert cc_after2["tick"] < cc_before["tick"]
            assert (bend_after2["tick"], bend_after2["value"]) == (bend_after["tick"], bend_after["value"])

            open_midi_clip_actions(page).get_by_role("menuitem", name="Add lane").click()
            page.wait_for_timeout(180)
            assert not open_midi_clip_actions(page).get_by_role("menuitem", name="Add lane").is_enabled()
            open_midi_clip_actions(page).get_by_role("menuitem", name="Remove lane").click()
            page.wait_for_timeout(250)
            assert open_midi_clip_actions(page).get_by_role("menuitem", name="Add lane").is_enabled()
            ARTIFACTS.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(ARTIFACTS / "04_simultaneous_controller_lanes.png"), full_page=True)
            page.reload(wait_until="networkidle")
            page.wait_for_timeout(700)
            persisted_lanes = page.evaluate("() => JSON.parse(window.localStorage.getItem('bdf_studio_midi_controller_lanes') || '[]')")
            assert len(persisted_lanes) == 2
            arrangement = page.locator(".arrangement-content canvas")
            box = arrangement.bounding_box()
            assert box
            state = httpx.get(f"{base}/api/projects/{project['id']}", headers=loopback_auth_headers()).json()
            clip = next(track for track in state["tracks"] if track["type"] == "midi")["midi_clips"][0]
            arrangement_x = box["x"] + (clip["start_ticks"] / state.get("ppq", 480)) * 112 + 20
            page.mouse.dblclick(arrangement_x, box["y"] + 110)
            page.wait_for_selector(".general-midi-editor")
            page.screenshot(path=str(ARTIFACTS / "05_simultaneous_controller_lanes_reloaded.png"), full_page=True)
            state = httpx.get(f"{base}/api/projects/{project['id']}", headers=loopback_auth_headers()).json()
            clip = next(track for track in state["tracks"] if track["type"] == "midi")["midi_clips"][0]
            assert len(clip["controller_curves"]["pitch_bend"]) == 1
            assert len(clip["controller_curves"]["cc64"]) == 1
            assert errors == []
            browser.close()
    finally:
        server.kill()
        server.wait(timeout=5)
