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
ARTIFACTS = ROOT / "artifacts/e2e_screenshots/general_midi_note_editing_qa"


def wait_health(base: str):
    deadline = time.time() + 10
    while time.time() < deadline:
        try:
            if httpx.get(f"{base}/api/health", timeout=0.5, headers=loopback_auth_headers()).status_code == 200:
                return
        except Exception:
            time.sleep(0.1)
    raise RuntimeError("server did not start")


def _wait_until(page, predicate, timeout_ms: int = 3000):
    deadline = time.time() + timeout_ms / 1000.0
    last = None
    while time.time() < deadline:
        last = predicate()
        if last:
            return last
        page.wait_for_timeout(100)
    return last


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_general_midi_multi_note_marquee_clipboard_drag_and_keyboard(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(tmp_path / "data")
    env["BDF_STUDIO_PORT"] = "8845"
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = "http://127.0.0.1:8845"
    try:
        wait_health(base)
        project = httpx.post(f"{base}/api/projects", json={"title": "General MIDI note editing QA"}, headers=loopback_auth_headers()).json()
        track = httpx.post(f"{base}/api/projects/{project['id']}/midi-tracks", json={"name": "Keys"}, headers=loopback_auth_headers()).json()["track"]
        clip = httpx.post(
            f"{base}/api/projects/{project['id']}/midi-clips",
            json={"track_id": track["id"], "start_ticks": 0, "duration_ticks": 1920, "name": "Theme"}, headers=loopback_auth_headers()
        ).json()["clip"]
        source_notes = [
            {"start_ticks": 0, "duration_ticks": 240, "pitch": 64, "velocity": 90},
            {"start_ticks": 240, "duration_ticks": 240, "pitch": 62, "velocity": 96},
            {"start_ticks": 480, "duration_ticks": 240, "pitch": 64, "velocity": 100},
        ]
        assert httpx.put(f"{base}/api/projects/{project['id']}/midi-clips/{clip['id']}/notes", json={"notes": source_notes}, headers=loopback_auth_headers()).status_code == 200

        def state_clip():
            state = httpx.get(f"{base}/api/projects/{project['id']}", headers=loopback_auth_headers()).json()
            return next(item for item in state["tracks"] if item["id"] == track["id"])["midi_clips"][0]

        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            page = browser.new_page(viewport={"width": 1400, "height": 900})
            errors = []
            page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
            page.goto(base, wait_until="networkidle")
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
            lane_height = 78

            def editor_x(local_tick):
                return ebox["x"] + key_width + (local_tick / ppq) * px_per_beat

            def framed_top_pitch():
                rows = max(6, int((ebox["height"] - lane_height - ruler_height) // 12))
                # The editor keeps the initial top pitch when the fixture is already visible.
                if 62 >= 84 - rows + 1 and 64 <= 84:
                    return 84
                _min_pitch, max_pitch, span = 62, 64, 3
                margin = max(2, (rows - span) // 2)
                return max(41 + rows - 1, min(108, max_pitch + margin))

            def note_y(pitch):
                return ebox["y"] + ruler_height + (framed_top_pitch() - pitch) * 12 + 6

            # Marquee selects the first two simultaneous-in-time adjacent notes while excluding the third.
            page.mouse.move(editor_x(2), note_y(64) - 12)
            page.mouse.down()
            page.mouse.move(editor_x(470), note_y(62) + 12, steps=6)
            page.mouse.up()
            page.wait_for_timeout(250)
            assert open_midi_clip_actions(page).get_by_role("menuitem", name="Copy notes").is_enabled()
            initial = state_clip()["notes"]
            source_ids = {note["id"] for note in initial[:2]}

            open_midi_clip_actions(page).get_by_role("menuitem", name="Copy notes").click()
            page.wait_for_timeout(150)
            page.mouse.click(editor_x(960), ebox["y"] + 9)
            page.wait_for_timeout(250)
            paste = open_midi_clip_actions(page).get_by_role("menuitem", name="Paste notes")
            assert paste.is_enabled(), paste.get_attribute("title")
            paste.click()
            _wait_until(page, lambda: len(state_clip()["notes"]) == 5)
            after_paste = state_clip()["notes"]
            assert len(after_paste) == 5
            pasted = sorted((note for note in after_paste if note["id"] not in {item["id"] for item in initial}), key=lambda note: note["start_ticks"])
            assert [(note["start_ticks"], note["duration_ticks"], note["pitch"], note["velocity"]) for note in pasted] == [
                (960, 240, 64, 90),
                (1200, 240, 62, 96),
            ]
            assert not {note["id"] for note in pasted} & source_ids
            ARTIFACTS.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(ARTIFACTS / "01_notes_pasted.png"), full_page=True)

            # Paste/undo/redo is one editable project transaction.
            page.keyboard.press("Control+z")
            _wait_until(page, lambda: len(state_clip()["notes"]) == 3)
            assert len(state_clip()["notes"]) == 3
            page.keyboard.press("Control+y")
            _wait_until(page, lambda: len(state_clip()["notes"]) == 5)
            assert len(state_clip()["notes"]) == 5

            # Keyboard arrows move the pasted group as a unit; Shift+arrows resize durations together.
            pasted_ids = {item["id"] for item in pasted}
            # The single-column actions menu overlaps the arrangement; bring the pointer back over
            # an empty part of the editor so the editor (not the arrangement) owns the arrow keys.
            page.mouse.move(ebox["x"] + ebox["width"] - 40, ebox["y"] + 60)
            page.keyboard.press("ArrowRight")
            _wait_until(
                page,
                lambda: [note["start_ticks"] for note in sorted((n for n in state_clip()["notes"] if n["id"] in pasted_ids), key=lambda n: n["start_ticks"])] == [1080, 1320],
            )
            moved = sorted((note for note in state_clip()["notes"] if note["id"] in pasted_ids), key=lambda note: note["start_ticks"])
            assert [note["start_ticks"] for note in moved] == [1080, 1320]
            page.keyboard.press("Shift+ArrowRight")
            _wait_until(
                page,
                lambda: [note["duration_ticks"] for note in sorted((n for n in state_clip()["notes"] if n["id"] in pasted_ids), key=lambda n: n["start_ticks"])] == [360, 360],
            )
            resized = sorted((note for note in state_clip()["notes"] if note["id"] in pasted_ids), key=lambda note: note["start_ticks"])
            assert [note["duration_ticks"] for note in resized] == [360, 360]

            # Dragging one member of the selected group moves both with the same clamped delta.
            page.mouse.move(editor_x(1140), note_y(64))
            page.mouse.down()
            page.mouse.move(ebox["x"] + 40, note_y(64), steps=7)
            page.mouse.up()
            _wait_until(
                page,
                lambda: [note["start_ticks"] for note in sorted((n for n in state_clip()["notes"] if n["id"] in pasted_ids), key=lambda n: n["start_ticks"])] == [0, 240],
            )
            dragged = sorted((note for note in state_clip()["notes"] if note["id"] in pasted_ids), key=lambda note: note["start_ticks"])
            assert [note["start_ticks"] for note in dragged] == [0, 240]
            assert dragged[1]["start_ticks"] - dragged[0]["start_ticks"] == 240
            assert [note["pitch"] for note in dragged] == [64, 62]
            page.screenshot(path=str(ARTIFACTS / "02_group_drag_clamped.png"), full_page=True)

            page.keyboard.press("Delete")
            _wait_until(page, lambda: len(state_clip()["notes"]) == 3)
            assert len(state_clip()["notes"]) == 3

            # Duplicating a selected range places truthful copies immediately after it with fresh ids.
            page.mouse.move(editor_x(2), note_y(64) - 12)
            page.mouse.down()
            page.mouse.move(editor_x(470), note_y(62) + 12, steps=6)
            page.mouse.up()
            page.wait_for_timeout(250)
            duplicate = open_midi_clip_actions(page).get_by_role("menuitem", name="Dup notes")
            assert duplicate.is_enabled(), duplicate.get_attribute("title")
            duplicate.click()
            _wait_until(page, lambda: len(state_clip()["notes"]) == 5)
            duplicated_state = state_clip()["notes"]
            assert len(duplicated_state) == 5
            assert sum(1 for note in duplicated_state if note["start_ticks"] == 480 and note["pitch"] == 64) == 2
            assert sum(1 for note in duplicated_state if note["start_ticks"] == 720 and note["pitch"] == 62) == 1
            assert len({note["id"] for note in duplicated_state}) == len(duplicated_state)

            page.reload(wait_until="networkidle")
            page.wait_for_timeout(800)
            assert len(state_clip()["notes"]) == 5
            assert not errors, errors[:3]
            assert page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth") == 0
            page.screenshot(path=str(ARTIFACTS / "03_reloaded.png"), full_page=True)

            # Pencil drawing is a real brush gesture: a rightward drag determines the
            # created note length, remains grid-quantized, and is one undo transaction.
            page.locator(f'[data-track-id="{track["id"]}"] .track-name').click()
            page.wait_for_selector(".general-midi-editor", timeout=5000)
            page.get_by_role("button", name="Brush", exact=True).click()
            page.wait_for_timeout(300)
            before_create = state_clip()["notes"]
            page.mouse.move(editor_x(1440), note_y(70))
            page.mouse.down()
            page.mouse.move(editor_x(1800), note_y(70), steps=7)
            page.mouse.up()
            _wait_until(page, lambda: len(state_clip()["notes"]) == len(before_create) + 1)
            after_create = state_clip()["notes"]
            assert len(after_create) == len(before_create) + 1
            created = next(note for note in after_create if note["id"] not in {item["id"] for item in before_create})
            assert (created["start_ticks"], created["duration_ticks"], created["pitch"], created["velocity"]) == (1440, 360, 70, 96)
            page.screenshot(path=str(ARTIFACTS / "04_brush_drag_created.png"), full_page=True)
            page.keyboard.press("Control+z")
            _wait_until(page, lambda: len(state_clip()["notes"]) == len(before_create))
            assert len(state_clip()["notes"]) == len(before_create)
            page.keyboard.press("Control+y")
            _wait_until(page, lambda: len(state_clip()["notes"]) == len(before_create) + 1)
            assert len(state_clip()["notes"]) == len(before_create) + 1

            # Normal small drags remain grid-quantized; Ctrl/⌘ bypasses snapping for
            # exact off-grid movement and right-edge resizing.
            def maybe_created_note():
                return next((note for note in state_clip()["notes"] if note["start_ticks"] >= 1440 and note["pitch"] == 70), None)

            def created_note():
                found = maybe_created_note()
                assert found is not None
                return found

            assert created_note()["start_ticks"] == 1440
            page.mouse.move(editor_x(1500), note_y(70))
            page.mouse.down()
            page.mouse.move(editor_x(1500) + 10, note_y(70), steps=3)
            page.mouse.up()
            page.wait_for_timeout(500)
            assert created_note()["start_ticks"] == 1440
            page.keyboard.down("Control")
            page.mouse.move(editor_x(1500), note_y(70))
            page.mouse.down()
            page.mouse.move(editor_x(1500) + 10, note_y(70), steps=3)
            page.mouse.up()
            page.keyboard.up("Control")
            _wait_until(page, lambda: (n := maybe_created_note()) is not None and n["start_ticks"] == 1483)
            assert created_note()["start_ticks"] == 1483
            page.keyboard.press("Control+z")
            _wait_until(page, lambda: (n := maybe_created_note()) is not None and n["start_ticks"] == 1440)
            assert created_note()["start_ticks"] == 1440
            page.keyboard.down("Control")
            page.mouse.move(editor_x(1800), note_y(70))
            page.mouse.down()
            page.mouse.move(editor_x(1800) + 10, note_y(70), steps=3)
            page.mouse.up()
            page.keyboard.up("Control")
            _wait_until(page, lambda: (n := maybe_created_note()) is not None and n["duration_ticks"] == 403)
            assert created_note()["duration_ticks"] == 403
            page.screenshot(path=str(ARTIFACTS / "05_ctrl_exact_move_resize.png"), full_page=True)
            browser.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=5)
        except subprocess.TimeoutExpired:
            server.kill()
