import os
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from tests.browser_utils import default_browser_executable, loopback_auth_headers

ROOT = Path(__file__).resolve().parent.parent
ARTIFACTS = ROOT / "artifacts/e2e_screenshots/scale_chord_background_qa"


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
def test_scale_and_chord_backgrounds_are_real_and_persistent(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(tmp_path / "data")
    env["BDF_STUDIO_PORT"] = "8847"
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = "http://127.0.0.1:8847"
    try:
        wait_health(base)
        project = httpx.post(f"{base}/api/projects", json={"title": "Scale background QA"}, headers=loopback_auth_headers()).json()
        track = httpx.post(f"{base}/api/projects/{project['id']}/midi-tracks", json={"name": "Keys"}, headers=loopback_auth_headers()).json()["track"]
        httpx.post(f"{base}/api/projects/{project['id']}/midi-clips", json={"track_id": track["id"], "start_ticks": 0, "duration_ticks": 1920, "name": "Theme"}, headers=loopback_auth_headers())
        response = httpx.post(f"{base}/api/projects/{project['id']}/chord-track/clips", json={"start_ticks": 0}, headers=loopback_auth_headers())
        assert response.status_code == 200, response.text

        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            page = browser.new_page(viewport={"width": 1400, "height": 900})
            errors = []
            page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
            page.goto(base, wait_until="networkidle")
            page.wait_for_timeout(700)
            page.locator(f'[data-track-id="{track["id"]}"] .track-name').click()
            page.wait_for_selector(".general-midi-editor", timeout=5000)
            page.wait_for_timeout(350)

            def pixel(selector, x, y):
                return page.evaluate(
                    """([selector, x, y]) => {
                      const canvas = document.querySelector(selector)
                      return Array.from(canvas.getContext('2d').getImageData(x, y, 1, 1).data)
                    }""",
                    [selector, x, y],
                )

            gm = ".general-midi-canvas-wrap canvas"
            # General MIDI uses topPitch 84, rowHeight 12, ruler 26. C5/D5/C#5 centers:
            c5 = (120, 176)
            d5 = (120, 152)
            csharp5 = (120, 164)
            c_before = pixel(gm, *c5)
            csharp_before = pixel(gm, *csharp5)
            page.locator('.general-midi-editor [aria-label="Scale background"]').click()
            page.wait_for_timeout(300)
            c_scale = pixel(gm, *c5)
            csharp_scale = pixel(gm, *csharp5)
            assert c_scale != c_before
            assert csharp_scale == csharp_before
            d_scale = pixel(gm, *d5)

            page.locator('.general-midi-editor [aria-label="Scale background settings"]').click()
            page.locator('.general-midi-editor select[aria-label="Scale mode"]').select_option("chord")
            page.wait_for_timeout(300)
            d_chord = pixel(gm, *d5)
            assert d_chord != d_scale
            ARTIFACTS.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(ARTIFACTS / "01_general_midi_chord_background.png"), full_page=True)

            page.reload(wait_until="networkidle")
            page.wait_for_timeout(800)
            page.locator(f'[data-track-id="{track["id"]}"] .track-name').click()
            page.wait_for_selector(".general-midi-editor", timeout=5000)
            page.wait_for_timeout(350)
            assert pixel(gm, *d5) == d_chord

            # The same truthful background control exists in the vocal piano roll rather
            # than remaining a dead Scale selector. Vocal uses topPitch 79/rowHeight 15.
            page.locator('.track-card').first.locator('.track-name').click()
            page.wait_for_selector(".piano-roll-canvas", timeout=5000)
            page.wait_for_timeout(350)
            vocal = ".piano-roll-canvas"
            vocal_c5 = (120, 142)
            page.locator('.piano-roll-shell [aria-label="Scale background"]').click()
            page.wait_for_timeout(250)
            vocal_off = pixel(vocal, *vocal_c5)
            page.locator('.piano-roll-shell [aria-label="Scale background"]').click()
            page.wait_for_timeout(250)
            vocal_on = pixel(vocal, *vocal_c5)
            assert vocal_on != vocal_off
            page.screenshot(path=str(ARTIFACTS / "02_vocal_chord_background.png"), full_page=True)

            page.set_viewport_size({"width": 1100, "height": 800})
            page.wait_for_timeout(350)
            assert page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth") == 0
            vocal_toolbar_height = page.locator(".piano-roll-shell .editor-toolbar").evaluate("el => el.getBoundingClientRect().height")
            assert vocal_toolbar_height <= 92
            page.screenshot(path=str(ARTIFACTS / "03_narrow_1100.png"), full_page=True)

            page.locator(f'[data-track-id="{track["id"]}"] .track-name').click()
            page.wait_for_selector(".general-midi-editor", timeout=5000)
            page.wait_for_timeout(350)
            assert page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth") == 0
            gm_toolbar_height = page.locator(".general-midi-toolbar").evaluate("el => el.getBoundingClientRect().height")
            assert gm_toolbar_height <= 92
            page.screenshot(path=str(ARTIFACTS / "04_narrow_general_midi_1100.png"), full_page=True)
            assert not errors, errors[:3]
            browser.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=5)
        except subprocess.TimeoutExpired:
            server.kill()


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_instrument_scale_fold_collapses_rows_without_deleting_notes(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(tmp_path / "data")
    env["BDF_STUDIO_PORT"] = "8854"
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = "http://127.0.0.1:8854"
    try:
        wait_health(base)
        project = httpx.post(f"{base}/api/projects", json={"title": "Scale fold QA"}, headers=loopback_auth_headers()).json()
        track = httpx.post(f"{base}/api/projects/{project['id']}/midi-tracks", json={"name": "Keys"}, headers=loopback_auth_headers()).json()["track"]
        clip = httpx.post(
            f"{base}/api/projects/{project['id']}/midi-clips",
            json={"track_id": track["id"], "start_ticks": 0, "duration_ticks": 1920, "name": "Theme"}, headers=loopback_auth_headers()
        ).json()["clip"]

        def state_notes():
            state = httpx.get(f"{base}/api/projects/{project['id']}", headers=loopback_auth_headers()).json()
            midi_track = next(item for item in state["tracks"] if item["id"] == track["id"])
            return midi_track["midi_clips"][0]["notes"]

        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            page = browser.new_page(viewport={"width": 1400, "height": 900})
            errors = []
            page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
            page.goto(base, wait_until="networkidle")
            page.locator(f'[data-track-id="{track["id"]}"] .track-name').click()
            page.wait_for_selector(".general-midi-editor", timeout=5000)
            page.wait_for_timeout(350)

            settings = page.locator('.general-midi-editor [aria-label="Scale background settings"]')
            settings.click()
            fold = page.locator('.general-midi-editor input[aria-label="Fold scale rows"]')
            assert fold.is_visible()
            fold.check()
            page.wait_for_timeout(350)
            assert page.evaluate("window.localStorage.getItem('bdf_studio_scale_fold')") == "on"
            page.keyboard.press("Escape")
            page.wait_for_timeout(120)

            editor = page.locator(".general-midi-canvas-wrap canvas")
            ebox = editor.bounding_box()
            assert ebox
            # Folded C major rows from C6 are compressed as C,B,A,G,F,E,D,C,B.
            # Row 8 is B4 rather than semitone row C#5/C5 territory.
            x = ebox["x"] + 358
            y = ebox["y"] + 26 + 8 * 12 + 6
            page.mouse.move(x, y)
            page.mouse.down()
            page.mouse.up()
            page.mouse.down()
            page.mouse.up()
            page.wait_for_timeout(500)
            notes = state_notes()
            assert len(notes) == 1
            assert notes[0]["pitch"] == 71
            page.keyboard.press("ArrowDown")
            page.wait_for_timeout(350)
            assert state_notes()[0]["pitch"] == 69  # A4, the next lower visible scale degree

            existing = state_notes()
            existing.extend(
                [
                    {"start_ticks": 0, "duration_ticks": 480, "pitch": 72, "velocity": 99},
                    {"start_ticks": 0, "duration_ticks": 480, "pitch": 73, "velocity": 99},
                ]
            )
            response = httpx.put(f"{base}/api/projects/{project['id']}/midi-clips/{clip['id']}/notes", json={"notes": existing}, headers=loopback_auth_headers())
            assert response.status_code == 200, response.text
            page.wait_for_timeout(500)

            def pixel(cx, cy):
                return page.evaluate(
                    """([x, y]) => {
                      const canvas = document.querySelector('.general-midi-canvas-wrap canvas')
                      return Array.from(canvas.getContext('2d').getImageData(x, y, 1, 1).data)
                    }""",
                    [cx, cy],
                )

            def bluish(px):
                return px[2] > 150 and px[1] > px[0]

            # C5 is compressed from unfolded row 12 (center y176) to scale row 7
            # (center y116). C#5 is not a row while folded, but its data survives.
            assert bluish(pixel(100, 116))
            assert not bluish(pixel(100, 176))
            pitches = sorted(note["pitch"] for note in state_notes())
            assert 72 in pitches and 73 in pitches
            ARTIFACTS.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(ARTIFACTS / "05_instrument_scale_folded.png"), full_page=True)

            settings.click()
            fold = page.locator('.general-midi-editor input[aria-label="Fold scale rows"]')
            assert fold.is_checked()
            fold.uncheck()
            page.wait_for_timeout(350)
            assert page.evaluate("window.localStorage.getItem('bdf_studio_scale_fold')") == "off"
            assert bluish(pixel(100, 164))
            assert bluish(pixel(100, 176))
            page.screenshot(path=str(ARTIFACTS / "06_instrument_scale_unfolded.png"), full_page=True)
            assert not errors, errors[:3]
            browser.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=5)
        except subprocess.TimeoutExpired:
            server.kill()


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_vocal_scale_fold_collapses_rows_without_deleting_notes(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(tmp_path / "data")
    env["BDF_STUDIO_PORT"] = "8855"
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = "http://127.0.0.1:8855"
    try:
        wait_health(base)
        project = httpx.post(f"{base}/api/projects", json={"title": "Vocal scale fold QA"}, headers=loopback_auth_headers()).json()
        track = project["tracks"][0]

        def state_notes():
            state = httpx.get(f"{base}/api/projects/{project['id']}", headers=loopback_auth_headers()).json()
            return next(item for item in state["tracks"] if item["id"] == track["id"])["notes"]

        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            page = browser.new_page(viewport={"width": 1400, "height": 900})
            errors = []
            page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
            page.goto(base, wait_until="networkidle")
            page.locator(f'[data-track-id="{track["id"]}"] .track-name').click()
            page.wait_for_selector(".piano-roll-canvas", timeout=5000)
            page.wait_for_timeout(350)

            editor = page.locator(".piano-roll-canvas")
            box = editor.bounding_box()
            assert box
            # Create and leave an out-of-scale C#5 selected before folding. Folded
            # pruning must make sure later keyboard edits cannot mutate it invisibly.
            pre_x = box["x"] + 500
            pre_y = box["y"] + 127
            page.mouse.move(pre_x, pre_y)
            page.mouse.down()
            page.mouse.up()
            page.mouse.down()
            page.mouse.up()
            _wait_until(page, lambda: len(state_notes()) == 1)
            page.keyboard.press("Escape")

            page.locator('.piano-roll-shell [aria-label="Scale background settings"]').click()
            fold = page.locator('.piano-roll-shell input[aria-label="Fold scale rows"]')
            assert fold.is_visible()
            fold.check()
            page.wait_for_timeout(350)
            assert page.evaluate("window.localStorage.getItem('bdf_studio_scale_fold')") == "on"
            page.keyboard.press("Escape")
            page.wait_for_timeout(120)

            editor = page.locator(".piano-roll-canvas")
            box = editor.bounding_box()
            assert box
            # Vocal defaults to topPitch G5(79), rowHeight 15, ruler 30. In folded
            # C major, row 4 is C5 (center y97.5) instead of chromatic-row math.
            x = box["x"] + 300
            y = box["y"] + 98
            page.mouse.move(x, y)
            page.mouse.down()
            page.mouse.up()
            page.mouse.down()
            page.mouse.up()
            notes = _wait_until(page, lambda: items if len(items := state_notes()) == 2 else None) or state_notes()
            assert len(notes) == 2
            created = next(note for note in notes if note["pitch"] == 72)
            assert created["pitch"] == 72
            assert any(note["pitch"] == 73 for note in notes)
            page.keyboard.press("Escape")
            page.keyboard.press("ArrowDown")
            _wait_until(page, lambda: sorted(note["pitch"] for note in state_notes()) == [71, 73])
            notes = state_notes()
            assert sorted(note["pitch"] for note in notes) == [71, 73]

            response = httpx.post(
                f"{base}/api/projects/{project['id']}/tracks/{track['id']}/notes",
                json={
                    "start_ticks": 0,
                    "duration_ticks": 240,
                    "pitch": 73,
                    "lyric": "啊",
                    "velocity": 100,
                    "clip_id": notes[0].get("clip_id"),
                }, headers=loopback_auth_headers()
            )
            assert response.status_code == 200, response.text
            page.wait_for_timeout(500)

            def pixel(cx, cy):
                return page.evaluate(
                    """([x, y]) => {
                      const canvas = document.querySelector('.piano-roll-canvas')
                      return Array.from(canvas.getContext('2d').getImageData(x, y, 1, 1).data)
                    }""",
                    [cx, cy],
                )

            def bright(px):
                return max(px[:3]) > 100

            # B4 is compressed to scale row 5 (center y112.5). Out-of-scale C#5
            # has no row and no velocity bar while folded, but remains in backend.
            assert bright(pixel(300, 113))
            assert not any(bright(pixel(80, yy)) for yy in range(32, 250))
            canvas_height = editor.evaluate("el => el.getBoundingClientRect().height")
            assert not bright(pixel(80, canvas_height - 10))
            assert sorted(note["pitch"] for note in state_notes()) == [71, 73, 73]
            ARTIFACTS.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(ARTIFACTS / "07_vocal_scale_folded.png"), full_page=True)

            page.locator('.piano-roll-shell [aria-label="Scale background settings"]').click()
            fold = page.locator('.piano-roll-shell input[aria-label="Fold scale rows"]')
            assert fold.is_checked()
            fold.uncheck()
            page.wait_for_timeout(400)
            assert page.evaluate("window.localStorage.getItem('bdf_studio_scale_fold')") == "off"
            # Unfolded chromatic rows restore C#5 around y128 and B4 around y158.
            assert bright(pixel(80, 128))
            assert bright(pixel(300, 158))
            assert bright(pixel(80, canvas_height - 10))
            page.screenshot(path=str(ARTIFACTS / "08_vocal_scale_unfolded.png"), full_page=True)
            assert not errors, errors[:3]
            browser.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=5)
        except subprocess.TimeoutExpired:
            server.kill()


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_chord_fold_uses_time_varying_union_in_instrument_and_vocal_editors(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(tmp_path / "data")
    env["BDF_STUDIO_PORT"] = "8856"
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = "http://127.0.0.1:8856"
    try:
        wait_health(base)
        project = httpx.post(f"{base}/api/projects", json={"title": "Chord fold QA"}, headers=loopback_auth_headers()).json()
        vocal_track = project["tracks"][0]
        midi_track = httpx.post(f"{base}/api/projects/{project['id']}/midi-tracks", json={"name": "Keys"}, headers=loopback_auth_headers()).json()["track"]
        midi_clip = httpx.post(
            f"{base}/api/projects/{project['id']}/midi-clips",
            json={"track_id": midi_track["id"], "start_ticks": 0, "duration_ticks": 3840, "name": "Theme"}, headers=loopback_auth_headers()
        ).json()["clip"]
        httpx.post(f"{base}/api/projects/{project['id']}/chord-track/clips", json={"start_ticks": 0}, headers=loopback_auth_headers()).json()["clip"]

        state = httpx.get(f"{base}/api/projects/{project['id']}", headers=loopback_auth_headers()).json()
        clip_state = state["chord_track"]["clips"][0]
        first, second = clip_state["chords"][0], clip_state["chords"][1]
        first.update({"start_ticks": 0, "duration_ticks": 1920, "root": 0, "quality": "major", "bass_pc": None})
        second.update({"start_ticks": 1920, "duration_ticks": 1920, "root": 2, "quality": "minor", "bass_pc": None})
        clip_state["chords"] = [first, second]
        clip_state["loop_count"] = 1
        response = httpx.put(f"{base}/api/projects/{project['id']}", json=state, headers=loopback_auth_headers())
        assert response.status_code == 200, response.text

        def midi_notes():
            state = httpx.get(f"{base}/api/projects/{project['id']}", headers=loopback_auth_headers()).json()
            track = next(item for item in state["tracks"] if item["id"] == midi_track["id"])
            return track["midi_clips"][0]["notes"]

        def vocal_notes():
            state = httpx.get(f"{base}/api/projects/{project['id']}", headers=loopback_auth_headers()).json()
            return next(item for item in state["tracks"] if item["id"] == vocal_track["id"])["notes"]

        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            page = browser.new_page(viewport={"width": 1400, "height": 900})
            errors = []
            page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
            page.goto(f"{base}/?qa=chord-fold", wait_until="networkidle")
            page.wait_for_timeout(700)
            page.locator(f'[data-track-id="{midi_track["id"]}"] .track-name').click()
            page.wait_for_selector(".general-midi-editor", timeout=5000)
            page.wait_for_timeout(350)

            response = httpx.put(
                f"{base}/api/projects/{project['id']}/midi-clips/{midi_clip['id']}/notes",
                json={"notes": [{"start_ticks": 0, "duration_ticks": 480, "pitch": 71, "velocity": 99}]}, headers=loopback_auth_headers()
            )
            assert response.status_code == 200, response.text
            page.wait_for_timeout(450)
            canvas = page.locator(".general-midi-canvas-wrap canvas")
            box = canvas.bounding_box()
            assert box
            # Select visible chromatic B4 before folding. Once B4 is hidden by the
            # chord fold, the stale selection must be pruned rather than allowing
            # invisible deletion/mutation.
            page.mouse.click(box["x"] + 100, box["y"] + 188)
            page.wait_for_timeout(250)

            page.locator('.general-midi-editor [aria-label="Scale background settings"]').click()
            page.locator('.general-midi-editor select[aria-label="Scale mode"]').select_option("chord")
            fold = page.locator('.general-midi-editor input[aria-label="Fold scale rows"]')
            assert fold.is_visible()
            assert fold.is_enabled()
            fold.check()
            page.wait_for_timeout(400)
            assert page.evaluate("window.localStorage.getItem('bdf_studio_scale_mode')") == "chord"
            assert page.evaluate("window.localStorage.getItem('bdf_studio_scale_fold')") == "on"
            page.keyboard.press("Escape")
            page.wait_for_timeout(120)
            page.evaluate("document.activeElement && document.activeElement.blur()")
            page.keyboard.press("Delete")
            page.wait_for_timeout(300)
            assert [note["pitch"] for note in midi_notes()] == [71]

            canvas = page.locator(".general-midi-canvas-wrap canvas")
            box = canvas.bounding_box()
            assert box
            # Union of visible C-major and D-minor tones is C/D/E/F/G/A. With
            # General MIDI topPitch C6, compressed row 6 is C5 (center y=104).
            x = box["x"] + 350
            y = box["y"] + 104
            page.mouse.move(x, y)
            page.mouse.down()
            page.mouse.up()
            page.mouse.down()
            page.mouse.up()
            _wait_until(page, lambda: sorted(note["pitch"] for note in midi_notes()) == [71, 72])
            assert sorted(note["pitch"] for note in midi_notes()) == [71, 72]
            page.keyboard.press("ArrowDown")
            created = _wait_until(
                page,
                lambda: note if (items := midi_notes()) and (note := max(items, key=lambda n: n["start_ticks"]))["pitch"] == 69 else None,
            ) or max(midi_notes(), key=lambda note: note["start_ticks"])
            assert created["pitch"] == 69  # A4, the next lower chord-fold degree

            def gm_pixel(cx, cy):
                return page.evaluate(
                    """([x, y]) => {
                      const canvas = document.querySelector('.general-midi-canvas-wrap canvas')
                      const scale = canvas.width / canvas.getBoundingClientRect().width
                      return Array.from(canvas.getContext('2d').getImageData(x * scale, y * scale, 1, 1).data)
                    }""",
                    [cx, cy],
                )

            def note_colored(px):
                return max(px[:3]) > 100

            # A4 is compressed to row 7 (center y=116); B4 is outside the chord
            # union, so it is hidden rather than deleted.
            assert note_colored(gm_pixel(340, 116))
            assert not note_colored(gm_pixel(100, 152))
            assert sorted(note["pitch"] for note in midi_notes()) == [69, 71]
            page.screenshot(path=str(ARTIFACTS / "09_instrument_chord_folded.png"), full_page=True)

            # The same chord-fold mode applies to the vocal editor. Vocal topPitch
            # is G5, so row 4 is C5 (center y≈97); ArrowDown reaches A4.
            page.locator(f'[data-track-id="{vocal_track["id"]}"] .track-name').click()
            page.wait_for_selector(".piano-roll-canvas", timeout=5000)
            page.wait_for_timeout(450)
            vocal_canvas = page.locator(".piano-roll-canvas")
            vocal_box = vocal_canvas.bounding_box()
            assert vocal_box
            x = vocal_box["x"] + 300
            y = vocal_box["y"] + 98
            page.mouse.move(x, y)
            page.mouse.down()
            page.mouse.up()
            page.mouse.down()
            page.mouse.up()
            _wait_until(page, lambda: [note["pitch"] for note in vocal_notes()] == [72])
            assert [note["pitch"] for note in vocal_notes()] == [72]
            page.keyboard.press("Escape")
            page.keyboard.press("ArrowDown")
            _wait_until(page, lambda: (items := vocal_notes()) and items[0]["pitch"] == 69)
            assert vocal_notes()[0]["pitch"] == 69

            state = httpx.get(f"{base}/api/projects/{project['id']}", headers=loopback_auth_headers()).json()
            vocal_state = next(item for item in state["tracks"] if item["id"] == vocal_track["id"])
            vocal_state["notes"].append(
                {
                    "id": "hidden_b4",
                    "start_ticks": 0,
                    "duration_ticks": 240,
                    "pitch": 71,
                    "lyric": "啊",
                    "velocity": 90,
                    "phonemes": [],
                    "pitch_curve": [],
                    "pitch_snap_first": True,
                    "vibrato": None,
                    "techniques": [],
                    "clip_id": vocal_state["notes"][0].get("clip_id"),
                }
            )
            response = httpx.put(f"{base}/api/projects/{project['id']}", json=state, headers=loopback_auth_headers())
            assert response.status_code == 200, response.text
            page.wait_for_timeout(500)
            assert sorted(note["pitch"] for note in vocal_notes()) == [69, 71]
            page.screenshot(path=str(ARTIFACTS / "10_vocal_chord_folded.png"), full_page=True)

            page.locator('.piano-roll-shell [aria-label="Scale background settings"]').click()
            vocal_fold = page.locator('.piano-roll-shell input[aria-label="Fold scale rows"]')
            assert vocal_fold.is_checked()
            vocal_fold.uncheck()
            page.wait_for_timeout(400)
            assert page.evaluate("window.localStorage.getItem('bdf_studio_scale_fold')") == "off"
            assert sorted(note["pitch"] for note in vocal_notes()) == [69, 71]
            page.screenshot(path=str(ARTIFACTS / "11_vocal_chord_unfolded.png"), full_page=True)
            assert not errors, errors[:3]
            browser.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=5)
        except subprocess.TimeoutExpired:
            server.kill()
