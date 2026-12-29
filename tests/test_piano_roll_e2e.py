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
)

ROOT = Path(__file__).resolve().parent.parent


def _wait_health(base: str, timeout: float = 10.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            if httpx.get(f"{base}/api/health", timeout=0.5, headers=loopback_auth_headers()).status_code == 200:
                return
        except Exception:
            time.sleep(0.1)
    raise RuntimeError("test server did not become healthy")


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
def test_piano_roll_marquee_clipboard_and_velocity_lane(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available for canvas E2E test")

    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(tmp_path / "data")
    env["BDF_STUDIO_PORT"] = "8799"
    server = subprocess.Popen(
        [sys.executable, "-m", "bdf_studio.server.app"],
        cwd=ROOT,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    base = "http://127.0.0.1:8799"
    try:
        _wait_health(base)
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            page = browser.new_page(viewport={"width": 1400, "height": 900})
            dismiss_first_run_welcome(page)
            errors = []
            page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
            page.goto(base, wait_until="networkidle")
            page.locator(".new-project").click()
            page.wait_for_timeout(350)
            toolbar_metrics = page.evaluate("""() => {
              const toolbar = document.querySelector('.editor-toolbar')
              const rect = toolbar.getBoundingClientRect()
              return { client: toolbar.clientWidth, scroll: toolbar.scrollWidth, height: rect.height }
            }""")
            assert toolbar_metrics["scroll"] <= toolbar_metrics["client"] + 1
            assert toolbar_metrics["height"] <= 64
            automation_metrics = page.evaluate("""() => {
              const header = document.querySelector('.automation-header')
              return { client: header.clientWidth, scroll: header.scrollWidth }
            }""")
            assert automation_metrics["scroll"] <= automation_metrics["client"] + 1
            assert page.locator('button', has_text="Lyrics…").first.is_visible()
            assert page.locator('label', has_text="Grid").first.is_visible()

            box = page.locator(".piano-roll-canvas").bounding_box()
            assert box

            def drag_note(x, y, w=55):
                page.mouse.move(box["x"] + x, box["y"] + y)
                page.mouse.down()
                page.mouse.move(box["x"] + x + w, box["y"] + y, steps=4)
                page.mouse.up()
                page.wait_for_timeout(60)

            # Creation remains on the documented Note Brush; Note Mover is now the default.
            page.locator('button[title="Note Brush (B); drag to draw, hold Ctrl/⌘ for off-grid editing"]').click()
            # Three notes at pitches C4/E4/G4-ish rows in the default viewport.
            drag_note(150, 315)
            drag_note(285, 285)
            drag_note(420, 255)

            page.locator('button[title="Note Mover (V); select/move"]').click()
            page.mouse.move(box["x"] + 120, box["y"] + 270)
            page.mouse.down()
            page.mouse.move(box["x"] + 370, box["y"] + 340, steps=6)
            page.mouse.up()
            assert page.locator(".selection-count").inner_text() == "2 selected"

            # Multi-select movement is bidirectional. One grid step is exactly 28px at
            # the default 112px/beat zoom; one row is one semitone.
            page.mouse.move(box["x"] + 180, box["y"] + 315)
            page.mouse.down()
            page.mouse.move(box["x"] + 208, box["y"] + 300, steps=4)
            page.mouse.up()
            project_id = httpx.get(f"{base}/api/projects", headers=loopback_auth_headers()).json()[0]["id"]

            def get_notes():
                return httpx.get(f"{base}/api/projects/{project_id}", headers=loopback_auth_headers()).json()["tracks"][0]["notes"]

            def get_note_360():
                return next((n for n in get_notes() if n["start_ticks"] == 360), None)

            _wait_until(
                page,
                lambda: [(n["start_ticks"], n["pitch"]) for n in get_notes()[:2]] == [(480, 61), (1080, 63)],
            )
            moved = get_notes()
            assert [(n["start_ticks"], n["pitch"]) for n in moved[:2]] == [(480, 61), (1080, 63)]
            page.mouse.move(box["x"] + 208, box["y"] + 300)
            page.mouse.down()
            page.mouse.move(box["x"] + 180, box["y"] + 315, steps=4)
            page.mouse.up()
            _wait_until(
                page,
                lambda: [(n["start_ticks"], n["pitch"]) for n in get_notes()[:2]] == [(360, 60), (960, 62)],
            )
            restored = get_notes()
            assert [(n["start_ticks"], n["pitch"]) for n in restored[:2]] == [(360, 60), (960, 62)]

            page.keyboard.press("Control+c")
            page.mouse.click(box["x"] + 660, box["y"] + 15)
            page.keyboard.press("Control+v")
            _wait_until(page, lambda: page.locator(".selection-count").inner_text() == "2 selected")
            assert page.locator(".selection-count").inner_text() == "2 selected"
            page.keyboard.press("Control+d")
            _wait_until(page, lambda: len(get_notes()) == 7)
            project = httpx.get(f"{base}/api/projects/{project_id}", headers=loopback_auth_headers()).json()
            notes = project["tracks"][0]["notes"]
            assert len(notes) == 7  # 3 original + 2 pasted + 2 duplicated

            # Velocity lane is the bottom strip; x=170 lies inside the first note body.
            page.mouse.move(box["x"] + 180, box["y"] + box["height"] - 35)
            page.mouse.down()
            page.mouse.move(box["x"] + 180, box["y"] + box["height"] - 8, steps=3)
            page.mouse.up()
            _wait_until(page, lambda: (n := get_note_360()) is not None and n["velocity"] < 20)
            project = httpx.get(f"{base}/api/projects/{project_id}", headers=loopback_auth_headers()).json()
            velocities = {note["start_ticks"]: note["velocity"] for note in project["tracks"][0]["notes"]}
            assert velocities[360] < 20

            page.mouse.click(box["x"] + 180, box["y"] + 315, button="right")
            assert page.locator(".piano-context-menu").count() == 1
            page.locator(".piano-context-menu button", has_text="Vibrato").click()
            assert page.locator(".vibrato-editor").count() == 1
            page.locator(".vibrato-enable input").check()
            page.locator(".vibrato-editor input[type='range']").nth(1).evaluate(
                """(el) => {
                  Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(el, '80')
                  el.dispatchEvent(new Event('input', { bubbles: true }))
                  el.dispatchEvent(new Event('change', { bubbles: true }))
                }"""
            )
            page.locator(".vibrato-header button").click()
            _wait_until(
                page,
                lambda: (n := get_note_360()) is not None and n.get("vibrato") and n["vibrato"].get("depth_cents") == 80,
            )
            first = get_note_360()
            assert first is not None
            assert first["vibrato"]["depth_cents"] == 80
            assert first["vibrato"]["frequency_hz"] == 5.2
            page.keyboard.press("Control+z")
            _wait_until(page, lambda: (n := get_note_360()) is not None and n.get("vibrato") is None)
            first = get_note_360()
            assert first is not None
            assert first["vibrato"] is None

            # Shortcut 4 enables the direct vibrato tool. Dragging right-to-left
            # inside the first note creates an undoable vibrato whose length follows
            # the horizontal gesture and whose depth follows vertical distance.
            page.keyboard.press("4")
            assert "active" in (page.locator('button[title^="Vibrato tool"]').get_attribute("class") or "")
            page.mouse.move(box["x"] + 200, box["y"] + 315)
            page.mouse.down()
            page.mouse.move(box["x"] + 175, box["y"] + 345, steps=5)
            page.mouse.up()
            _wait_until(page, lambda: (n := get_note_360()) is not None and n.get("vibrato") is not None)
            first = get_note_360()
            assert first is not None and first["vibrato"] is not None
            direct_vibrato = dict(first["vibrato"])
            assert 0.0 < direct_vibrato["start_ratio"] < 1.0
            assert direct_vibrato["depth_cents"] > 0
            page.keyboard.press("Control+z")
            _wait_until(page, lambda: (n := get_note_360()) is not None and n.get("vibrato") is None)
            first = get_note_360()
            assert first is not None
            assert first["vibrato"] is None
            page.keyboard.press("Control+Shift+z")
            _wait_until(page, lambda: (n := get_note_360()) is not None and n.get("vibrato") == direct_vibrato)
            first = get_note_360()
            assert first is not None
            assert first["vibrato"] == direct_vibrato
            page.keyboard.press("Control+z")
            _wait_until(page, lambda: (n := get_note_360()) is not None and n.get("vibrato") is None)
            project = httpx.get(f"{base}/api/projects/{project_id}", headers=loopback_auth_headers()).json()

            # Manual phoneme override is timed by the backend and round-trips into the note.
            httpx.patch(
                f"{base}/api/projects/{project_id}/tracks/{project['tracks'][0]['id']}/notes/{first['id']}",
                json={"lyric": "你"}, headers=loopback_auth_headers()
            )
            _wait_until(page, lambda: (n := get_note_360()) is not None and n.get("lyric") == "你")
            page.mouse.click(box["x"] + 180, box["y"] + 315, button="right")
            page.locator(".piano-context-menu button", has_text="Phonemes").click()
            assert page.locator(".phoneme-editor").count() == 1
            page.locator(".phoneme-editor input").first.fill("m i")
            page.locator(".phoneme-actions button", has_text="Apply").click()
            _wait_until(
                page,
                lambda: (n := get_note_360()) is not None and [item["symbol"] for item in n.get("phonemes", [])] == ["m", "i"],
            )
            project = httpx.get(f"{base}/api/projects/{project_id}", headers=loopback_auth_headers()).json()
            first = next(note for note in project["tracks"][0]["notes"] if note["start_ticks"] == 360)
            assert [item["symbol"] for item in first["phonemes"]] == ["m", "i"]
            assert first["phonemes"][0]["start_ms"] < 0
            assert first["phonemes"][1]["start_ms"] == 0
            page.mouse.click(box["x"] + 180, box["y"] + 315, button="right")
            page.locator(".piano-context-menu button", has_text="Phonemes").click()
            page.locator(".phoneme-actions button", has_text="Reset auto").click()
            _wait_until(
                page,
                lambda: (n := get_note_360()) is not None and bool(n.get("phonemes")) and n["phonemes"][0]["symbol"] == "n",
            )
            project = httpx.get(f"{base}/api/projects/{project_id}", headers=loopback_auth_headers()).json()
            first = next(note for note in project["tracks"][0]["notes"] if note["start_ticks"] == 360)
            assert first["phonemes"][0]["symbol"] == "n"

            # Phoneme boundaries are draggable in the Breath & Phoneme lane while preserving contiguity.
            track_id = project["tracks"][0]["id"]
            project["tracks"][0]["language"] = "en"
            httpx.put(f"{base}/api/projects/{project_id}", json=project, headers=loopback_auth_headers()).raise_for_status()
            response = httpx.patch(f"{base}/api/projects/{project_id}/tracks/{track_id}/notes/{first['id']}", json={"lyric": "sing", "phonemes": []}, headers=loopback_auth_headers())
            assert response.status_code == 200, response.text
            _wait_until(
                page,
                lambda: (n := get_note_360()) is not None and [item["symbol"] for item in n.get("phonemes", [])] == ["s", "ɪ", "ŋ"],
            )
            project = httpx.get(f"{base}/api/projects/{project_id}", headers=loopback_auth_headers()).json()
            first = next(note for note in project["tracks"][0]["notes"] if note["start_ticks"] == 360)
            assert [item["symbol"] for item in first["phonemes"]] == ["s", "ɪ", "ŋ"]
            page.locator('button', has_text="Breath & Phoneme").click()
            page.wait_for_timeout(250)
            automation_box = page.locator(".automation-canvas-wrap canvas").bounding_box()
            assert automation_box
            duration_ms = first["duration_ticks"] * 60000 / project["bpm"] / project["ppq"]
            note_x = 74 + (first["start_ticks"] / project["ppq"]) * 112
            note_w = (first["duration_ticks"] / project["ppq"]) * 112
            px_per_ms = note_w / duration_ms
            vowel = first["phonemes"][1]
            original_boundary = vowel["start_ms"] + vowel["duration_ms"]
            boundary_x = automation_box["x"] + note_x + original_boundary * px_per_ms
            boundary_y = automation_box["y"] + 95
            page.mouse.move(boundary_x, boundary_y)
            page.mouse.down()
            page.mouse.move(boundary_x + 10, boundary_y, steps=4)
            page.mouse.up()
            _wait_until(
                page,
                lambda: (n := get_note_360()) is not None and len(n.get("phonemes", [])) >= 3 and n["phonemes"][2]["start_ms"] > original_boundary + 20,
            )
            project = httpx.get(f"{base}/api/projects/{project_id}", headers=loopback_auth_headers()).json()
            first = next(note for note in project["tracks"][0]["notes"] if note["start_ticks"] == 360)
            moved_vowel, moved_coda = first["phonemes"][1], first["phonemes"][2]
            assert moved_coda["start_ms"] > original_boundary + 20
            assert abs(moved_vowel["start_ms"] + moved_vowel["duration_ms"] - moved_coda["start_ms"]) < 0.8
            page.keyboard.press("Control+z")
            _wait_until(
                page,
                lambda: (n := get_note_360()) is not None and len(n.get("phonemes", [])) >= 3 and abs(n["phonemes"][2]["start_ms"] - original_boundary) < 0.8,
            )
            project = httpx.get(f"{base}/api/projects/{project_id}", headers=loopback_auth_headers()).json()
            first = next(note for note in project["tracks"][0]["notes"] if note["start_ticks"] == 360)
            assert abs(first["phonemes"][2]["start_ms"] - original_boundary) < 0.8

            # ACE-style pitch anchors are created as one curve session: double-click starts,
            # subsequent clicks append, and right-click commits.
            page.locator('button[title^="Per-note pitch anchors"]').click()
            page.mouse.click(box["x"] + 180, box["y"] + 322, click_count=2)
            page.wait_for_timeout(120)
            page.mouse.click(box["x"] + 200, box["y"] + 315)
            page.wait_for_timeout(80)
            page.mouse.click(box["x"] + 220, box["y"] + 329)
            page.wait_for_timeout(80)
            page.mouse.click(box["x"] + 230, box["y"] + 322, button="right")
            _wait_until(
                page,
                lambda: (n := get_note_360()) is not None and len(n.get("pitch_curve", [])) == 3,
            )
            project = httpx.get(f"{base}/api/projects/{project_id}", headers=loopback_auth_headers()).json()
            first = next(note for note in project["tracks"][0]["notes"] if note["start_ticks"] == 360)
            assert len(first["pitch_curve"]) == 3
            assert max(point["cents"] for point in first["pitch_curve"]) > 30
            assert min(point["cents"] for point in first["pitch_curve"]) < -30

            point = sorted(first["pitch_curve"], key=lambda item: item["offset_ms"])[0]
            duration_ms = first["duration_ticks"] * 60000 / project["bpm"] / project["ppq"]
            note_x = 74 + (first["start_ticks"] / project["ppq"]) * 112
            note_w = (first["duration_ticks"] / project["ppq"]) * 112
            note_y = 30 + (79 - first["pitch"]) * 15
            handle_x = box["x"] + note_x + 2 + (point["offset_ms"] / duration_ms) * max(1, note_w - 4)
            handle_y = box["y"] + note_y + 7.5 - point["cents"] / 100 * 15
            before_cents = point["cents"]
            page.mouse.move(handle_x, handle_y)
            page.mouse.down()
            page.mouse.move(handle_x, handle_y + 3, steps=3)
            page.mouse.up()
            _wait_until(
                page,
                lambda: (n := get_note_360()) is not None
                and bool(n.get("pitch_curve"))
                and min(n["pitch_curve"], key=lambda item: abs(item["offset_ms"] - point["offset_ms"]))["cents"] < before_cents,
            )
            project = httpx.get(f"{base}/api/projects/{project_id}", headers=loopback_auth_headers()).json()
            first = next(note for note in project["tracks"][0]["notes"] if note["start_ticks"] == 360)
            moved = min(first["pitch_curve"], key=lambda item: abs(item["offset_ms"] - point["offset_ms"]))
            assert moved["cents"] < before_cents

            page.keyboard.down("Alt")
            page.mouse.move(handle_x, handle_y + 3)
            page.mouse.down()
            page.mouse.up()
            page.keyboard.up("Alt")
            _wait_until(
                page,
                lambda: (n := get_note_360()) is not None and len(n.get("pitch_curve", [])) == 2,
            )
            project = httpx.get(f"{base}/api/projects/{project_id}", headers=loopback_auth_headers()).json()
            first = next(note for note in project["tracks"][0]["notes"] if note["start_ticks"] == 360)
            assert len(first["pitch_curve"]) == 2

            # Clipboard persists across vocal-track switches inside the shared editor.
            page.locator('button[title="Note Mover (V); select/move"]').click()
            page.mouse.click(box["x"] + 180, box["y"] + 315)
            page.keyboard.press("Control+c")
            page.locator('button[aria-label="Add track"]').click()
            page.locator('.rail-menu-item', has_text="+ Vocal").click()
            _wait_until(page, lambda: len(httpx.get(f"{base}/api/projects/{project_id}", headers=loopback_auth_headers()).json()["tracks"]) == 2)
            page.locator('.track-card').last.click(position={"x": 8, "y": 8})
            # Paste is scoped to the shared editor: move the pointer back over the
            # piano roll for the newly selected track before pressing Ctrl+V.
            editor_box = page.locator(".piano-roll-canvas").bounding_box()
            assert editor_box
            page.mouse.move(editor_box["x"] + editor_box["width"] / 2, editor_box["y"] + editor_box["height"] / 2)
            page.wait_for_timeout(80)
            page.keyboard.press("Control+v")
            _wait_until(
                page,
                lambda: (tracks := httpx.get(f"{base}/api/projects/{project_id}", headers=loopback_auth_headers()).json()["tracks"])
                and len(tracks) == 2
                and len(tracks[1]["notes"]) == 1,
            )
            project = httpx.get(f"{base}/api/projects/{project_id}", headers=loopback_auth_headers()).json()
            assert len(project["tracks"]) == 2
            assert len(project["tracks"][1]["notes"]) == 1
            assert project["tracks"][1]["notes"][0]["pitch"] == 60

            # Narrower widths may wrap onto additional compact rows, but must not
            # reintroduce horizontal toolbar scrolling or hide the editing controls.
            page.set_viewport_size({"width": 1100, "height": 760})
            page.wait_for_timeout(250)
            narrow_metrics = page.evaluate("""() => {
              const toolbar = document.querySelector('.editor-toolbar')
              return { client: toolbar.clientWidth, scroll: toolbar.scrollWidth, height: toolbar.getBoundingClientRect().height }
            }""")
            assert narrow_metrics["scroll"] <= narrow_metrics["client"] + 1
            assert narrow_metrics["height"] <= 92
            narrow_automation = page.evaluate("""() => {
              const header = document.querySelector('.automation-header')
              return { client: header.clientWidth, scroll: header.scrollWidth, height: header.getBoundingClientRect().height }
            }""")
            assert narrow_automation["scroll"] <= narrow_automation["client"] + 1
            assert narrow_automation["height"] <= 76
            page.locator('.automation-header button', has_text="Dynamic").first.click()
            assert page.locator('.automation-header button', has_text="Line").first.is_visible()
            assert page.locator('.automation-header button', has_text="Erase").first.is_visible()
            assert page.locator('button', has_text="Lyrics…").first.is_visible()
            assert page.locator('label', has_text="Grid").first.is_visible()
            assert errors == []
            browser.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=5)
        except subprocess.TimeoutExpired:
            server.kill()
