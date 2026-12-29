import os
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from bdf_studio.core.models import AudioClip, MidiClip, MidiNote, Note, Project, Track, TrackType
from bdf_studio.core.project_store import ProjectStore
from tests.browser_utils import default_browser_executable, loopback_auth_headers

ROOT = Path(__file__).resolve().parent.parent
ARTIFACTS = ROOT / "artifacts/e2e_screenshots/vocal_arrangement_range_qa"
PPQ = 480
PX_PER_BEAT = 112
LABEL_WIDTH = 0  # the arrangement canvas has no label gutter; the track rail is a separate element


def wait_health(base: str):
    deadline = time.time() + 10
    while time.time() < deadline:
        try:
            if httpx.get(f"{base}/api/health", timeout=0.5, headers=loopback_auth_headers()).status_code == 200:
                return
        except Exception:
            time.sleep(0.1)
    raise RuntimeError("server did not start")


def x_for_tick(ticks: int) -> float:
    return LABEL_WIDTH + (ticks / PPQ) * PX_PER_BEAT


def wait_saved(base: str, project_id: str, predicate, timeout=5):
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        last = httpx.get(f"{base}/api/projects/{project_id}", headers=loopback_auth_headers()).json()
        if predicate(last):
            return last
        time.sleep(0.12)
    raise AssertionError(f"timed out waiting for project state: {last['tracks'][0]['notes'] if last else None}")


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_vocal_arrangement_range_copy_paste_split_delete_browser(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    data = tmp_path / "data"
    project = Project(title="Vocal Range QA", ppq=PPQ)
    vocal = Track(name="Lead Vocal", type=TrackType.VOCAL)
    vocal.notes = [
        Note(start_ticks=240, duration_ticks=960, pitch=60, lyric="你"),
        Note(start_ticks=1200, duration_ticks=480, pitch=62, lyric="好"),
    ]
    project.tracks.append(vocal)
    store = ProjectStore(data / "projects")
    store.save(project)

    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(data)
    env["BDF_STUDIO_PORT"] = "8831"
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = "http://127.0.0.1:8831"
    try:
        wait_health(base)
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            page = browser.new_page(viewport={"width": 1400, "height": 900})
            errors = []
            page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
            page.goto(f"{base}/?qa=vocal-range", wait_until="networkidle")
            page.wait_for_timeout(900)
            box = page.locator(".arrangement-view canvas").bounding_box()
            assert box

            def select_range():
                page.mouse.move(box["x"] + x_for_tick(0) + 3, box["y"] + 54)
                page.mouse.down()
                page.mouse.move(box["x"] + x_for_tick(960), box["y"] + 30, steps=8)
                page.mouse.up()
                page.wait_for_timeout(220)

            def notes_state(saved):
                return [(n["start_ticks"], n["duration_ticks"], n["lyric"]) for n in saved["tracks"][0]["notes"]]

            select_range()
            ARTIFACTS.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(ARTIFACTS / "01_vocal_range_selection.png"), full_page=True)

            # Copy the partial vocal range. Pasting into its source range is an
            # explicit overlap failure rather than destructive lyric trimming.
            page.mouse.click(box["x"] + x_for_tick(480), box["y"] + 41, button="right")
            page.get_by_role("button", name="Copy selected part").click()
            page.wait_for_timeout(350)
            page.mouse.click(box["x"] + x_for_tick(480), box["y"] + 41, button="right")
            paste_button = page.get_by_role("button", name="Paste copied part at cursor")
            assert paste_button.is_enabled()
            paste_button.click()
            page.wait_for_selector(".clip-tool-error", timeout=3000)
            assert "overlaps existing notes" in page.locator(".clip-tool-error").inner_text()
            page.keyboard.press("Escape")

            # Paste the copied fragment into empty space; expressive continuation
            # semantics preserve the source syllable when the range starts exactly
            # on the note boundary; interior cuts become `-` continuations instead of
            # fabricating independent lyrics.
            page.mouse.click(box["x"] + x_for_tick(1920), box["y"] + 41, button="right")
            page.get_by_role("button", name="Paste copied part at cursor").click()
            wait_saved(base, project.id, lambda saved: any(n["start_ticks"] == 1920 and n["duration_ticks"] == 720 and n["lyric"] == "你" for n in saved["tracks"][0]["notes"]))
            saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
            pasted_clip = next((clip for clip in saved["tracks"][0].get("vocal_clips", []) if clip["start_ticks"] == 1920), None)
            assert pasted_clip and pasted_clip["duration_ticks"] == 720
            pasted_notes = [note for note in saved["tracks"][0]["notes"] if note["start_ticks"] >= 1920]
            assert pasted_notes and {note.get("clip_id") for note in pasted_notes} == {pasted_clip["id"]}
            page.screenshot(path=str(ARTIFACTS / "02_vocal_range_pasted.png"), full_page=True)

            # Undo restores the two original notes as one arrangement transaction.
            page.keyboard.press("Control+z")
            wait_saved(base, project.id, lambda saved: len(saved["tracks"][0]["notes"]) == 2)

            # Splitting the same range isolates the selected part using the real
            # sustained-vowel/phoneme splitter rather than naive lyric duplication.
            select_range()
            page.mouse.click(box["x"] + x_for_tick(480), box["y"] + 41, button="right")
            page.get_by_role("button", name="Split out selected part").click()
            wait_saved(base, project.id, lambda saved: len(saved["tracks"][0]["notes"]) == 3)
            saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
            assert notes_state(saved) == [(240, 720, "你"), (960, 240, "-"), (1200, 480, "好")]
            assert [(clip["start_ticks"], clip["duration_ticks"]) for clip in saved["tracks"][0].get("vocal_clips", [])] == [(240, 720), (960, 720)]
            page.keyboard.press("Control+z")
            wait_saved(base, project.id, lambda saved: len(saved["tracks"][0]["notes"]) == 2)

            # Deleting the selected range removes the covered portion and keeps
            # the right-hand continuation truthful.
            select_range()
            page.mouse.click(box["x"] + x_for_tick(480), box["y"] + 41, button="right")
            page.get_by_role("button", name="Delete selected part").click()
            wait_saved(base, project.id, lambda saved: notes_state(saved) == [(960, 240, "-"), (1200, 480, "好")])
            saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
            assert [(clip["start_ticks"], clip["duration_ticks"]) for clip in saved["tracks"][0].get("vocal_clips", [])] == [(960, 720)]
            page.screenshot(path=str(ARTIFACTS / "03_vocal_range_deleted.png"), full_page=True)

            unexpected_errors = [error for error in errors if "422 (Unprocessable Entity)" not in error and "status of 422" not in error]
            assert not unexpected_errors, unexpected_errors
            browser.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=4)
        except subprocess.TimeoutExpired:
            server.kill()


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_vocal_arrangement_range_drag_move_browser(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    data = tmp_path / "data"
    project = Project(title="Vocal Range Move QA", ppq=PPQ)
    vocal = Track(name="Lead Vocal", type=TrackType.VOCAL)
    vocal.notes = [
        Note(start_ticks=480, duration_ticks=960, pitch=60, lyric="你"),
        Note(start_ticks=1440, duration_ticks=480, pitch=62, lyric="好"),
    ]
    project.tracks.append(vocal)
    store = ProjectStore(data / "projects")
    store.save(project)

    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(data)
    env["BDF_STUDIO_PORT"] = "8832"
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = "http://127.0.0.1:8832"
    artifacts = ROOT / "artifacts/e2e_screenshots/vocal_arrangement_range_move_qa"
    try:
        wait_health(base)
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            page = browser.new_page(viewport={"width": 1400, "height": 900})
            errors = []
            page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
            page.goto(f"{base}/?qa=vocal-range-move", wait_until="networkidle")
            page.wait_for_timeout(900)
            box = page.locator(".arrangement-view canvas").bounding_box()
            assert box
            artifacts.mkdir(parents=True, exist_ok=True)

            def select_range():
                page.mouse.move(box["x"] + x_for_tick(240), box["y"] + 54)
                page.mouse.down()
                page.mouse.move(box["x"] + x_for_tick(1200), box["y"] + 30, steps=8)
                page.mouse.up()
                page.wait_for_timeout(220)

            def drag_selection(delta_ticks: int, screenshot: str | None = None):
                start_x = box["x"] + x_for_tick(720)
                start_y = box["y"] + 31
                end_x = start_x + (delta_ticks / PPQ) * PX_PER_BEAT
                page.mouse.move(start_x, start_y)
                page.mouse.down()
                page.mouse.move(end_x, start_y, steps=10)
                page.wait_for_timeout(180)
                if screenshot:
                    page.screenshot(path=str(artifacts / screenshot), full_page=True)
                page.mouse.up()

            def notes_state(saved):
                return [(n["start_ticks"], n["duration_ticks"], n["lyric"]) for n in saved["tracks"][0]["notes"]]

            select_range()
            # First attempt moves the selected 480–1200 fragment directly into
            # the unselected second syllable at 1440. The backend must reject it
            # without partially splitting/moving lyric-bearing notes.
            drag_selection(960, "01_move_collision_preview.png")
            page.wait_for_selector(".clip-tool-error", timeout=4000)
            assert "overlaps unselected notes" in page.locator(".clip-tool-error").inner_text()
            saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
            assert notes_state(saved) == [(480, 960, "你"), (1440, 480, "好")]

            # A valid leftward drag commits through the truth-preserving backend
            # splitter: selected 480–1200 becomes 0–720, while the unselected
            # right-hand fragment is a truthful `-` continuation at 1200–1440.
            drag_selection(-480, "02_move_valid_preview.png")
            wait_saved(base, project.id, lambda saved: notes_state(saved) == [(0, 720, "你"), (1200, 240, "-"), (1440, 480, "好")])
            page.wait_for_timeout(250)
            page.screenshot(path=str(artifacts / "03_move_committed.png"), full_page=True)

            # The complete backend move is one undoable arrangement transaction.
            page.keyboard.press("Control+z")
            wait_saved(base, project.id, lambda saved: notes_state(saved) == [(480, 960, "你"), (1440, 480, "好")])

            # Redo the move from a fresh original-range selection and verify
            # reload persistence of the moved/split notes.
            select_range()
            drag_selection(-480)
            wait_saved(base, project.id, lambda saved: len(saved["tracks"][0]["notes"]) == 3)
            page.reload(wait_until="networkidle")
            page.wait_for_timeout(700)
            saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
            assert notes_state(saved) == [(0, 720, "你"), (1200, 240, "-"), (1440, 480, "好")]
            page.screenshot(path=str(artifacts / "04_move_reloaded.png"), full_page=True)

            unexpected_errors = [error for error in errors if "422 (Unprocessable Entity)" not in error and "status of 422" not in error]
            assert not unexpected_errors, unexpected_errors
            browser.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=4)
        except subprocess.TimeoutExpired:
            server.kill()


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_multi_vocal_arrangement_range_drag_move_browser(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    data = tmp_path / "data"
    project = Project(title="Multi Vocal Range Move QA", ppq=PPQ)
    lead = Track(name="Lead Vocal", type=TrackType.VOCAL)
    lead.notes = [Note(start_ticks=480, duration_ticks=960, pitch=60, lyric="你")]
    harmony = Track(name="Harmony", type=TrackType.VOCAL)
    harmony.notes = [
        Note(start_ticks=240, duration_ticks=480, pitch=64, lyric="好"),
        Note(start_ticks=1500, duration_ticks=480, pitch=65, lyric="呀"),
    ]
    project.tracks.extend([lead, harmony])
    store = ProjectStore(data / "projects")
    store.save(project)

    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(data)
    env["BDF_STUDIO_PORT"] = "8833"
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = "http://127.0.0.1:8833"
    artifacts = ROOT / "artifacts/e2e_screenshots/multi_vocal_range_move_qa"
    try:
        wait_health(base)
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            page = browser.new_page(viewport={"width": 1400, "height": 900})
            errors = []
            page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
            page.goto(f"{base}/?qa=multi-vocal-range-move", wait_until="networkidle")
            page.wait_for_timeout(900)
            box = page.locator(".arrangement-view canvas").bounding_box()
            assert box
            artifacts.mkdir(parents=True, exist_ok=True)

            def select_range():
                page.mouse.move(box["x"] + x_for_tick(240), box["y"] + 40)
                page.mouse.down()
                page.mouse.move(box["x"] + x_for_tick(1200), box["y"] + 110, steps=8)
                page.mouse.up()
                page.wait_for_timeout(240)

            def drag_selection(delta_ticks: int, screenshot: str | None = None):
                start_x = box["x"] + x_for_tick(720)
                start_y = box["y"] + 31
                end_x = start_x + (delta_ticks / PPQ) * PX_PER_BEAT
                page.mouse.move(start_x, start_y)
                page.mouse.down()
                page.mouse.move(end_x, start_y, steps=10)
                page.wait_for_timeout(180)
                if screenshot:
                    page.screenshot(path=str(artifacts / screenshot), full_page=True)
                page.mouse.up()

            def notes_state(saved):
                return [
                    [(n["start_ticks"], n["duration_ticks"], n["lyric"]) for n in track["notes"]]
                    for track in saved["tracks"][:2]
                ]

            original = [
                [(480, 960, "你")],
                [(240, 480, "好"), (1500, 480, "呀")],
            ]
            moved = [
                [(240, 720, "你"), (1200, 240, "-")],
                [(0, 480, "好"), (1500, 480, "呀")],
            ]

            select_range()
            # Harmony would collide with its unselected 呀 note. Although Lead's
            # move is valid in isolation, the atomic multi-track endpoint must
            # leave every vocal track untouched.
            drag_selection(960, "01_multi_collision_ghost.png")
            page.wait_for_selector(".clip-tool-error", timeout=4000)
            assert "overlaps unselected notes" in page.locator(".clip-tool-error").inner_text()
            saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
            assert notes_state(saved) == original

            # Drag far left. Harmony is the first track to reach tick zero, so the
            # whole multi-track group clamps together at -240 rather than each lane
            # clamping independently.
            drag_selection(-960, "02_multi_move_ghost.png")
            wait_saved(base, project.id, lambda saved: notes_state(saved) == moved)
            page.wait_for_timeout(250)
            page.screenshot(path=str(artifacts / "03_multi_move_committed.png"), full_page=True)

            page.keyboard.press("Control+z")
            wait_saved(base, project.id, lambda saved: notes_state(saved) == original)

            select_range()
            drag_selection(-960)
            wait_saved(base, project.id, lambda saved: notes_state(saved) == moved)
            page.reload(wait_until="networkidle")
            page.wait_for_timeout(700)
            saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
            assert notes_state(saved) == moved
            page.screenshot(path=str(artifacts / "04_multi_move_reloaded.png"), full_page=True)

            unexpected_errors = [error for error in errors if "422 (Unprocessable Entity)" not in error and "status of 422" not in error]
            assert not unexpected_errors, unexpected_errors
            browser.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=4)
        except subprocess.TimeoutExpired:
            server.kill()


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_mixed_arrangement_range_drag_move_browser(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    data = tmp_path / "data"
    project = Project(title="Mixed Range Move QA", ppq=PPQ)
    vocal = Track(name="Lead Vocal", type=TrackType.VOCAL)
    vocal.notes = [
        Note(start_ticks=480, duration_ticks=960, pitch=60, lyric="你"),
        Note(start_ticks=1440, duration_ticks=480, pitch=62, lyric="好"),
    ]
    midi = Track(name="Keys", type=TrackType.MIDI)
    midi_clip = MidiClip(start_ticks=240, duration_ticks=960, name="Keys part")
    midi_clip.notes = [MidiNote(start_ticks=0, duration_ticks=480, pitch=60, velocity=96)]
    midi.midi_clips = [midi_clip]
    audio = Track(name="Reference", type=TrackType.AUDIO)
    audio.clips = [AudioClip(path="missing.wav", start_ticks=960, duration_ticks=240, label="ref")]
    project.tracks.extend([vocal, midi, audio])
    store = ProjectStore(data / "projects")
    store.save(project)

    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(data)
    env["BDF_STUDIO_PORT"] = "8834"
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = "http://127.0.0.1:8834"
    artifacts = ROOT / "artifacts/e2e_screenshots/mixed_arrangement_range_move_qa"
    try:
        wait_health(base)
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            page = browser.new_page(viewport={"width": 1400, "height": 900})
            errors = []
            page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
            page.goto(f"{base}/?qa=mixed-arrangement-range-move", wait_until="networkidle")
            page.wait_for_timeout(900)
            box = page.locator(".arrangement-view canvas").bounding_box()
            assert box
            artifacts.mkdir(parents=True, exist_ok=True)

            def select_range():
                page.mouse.move(box["x"] + x_for_tick(240) + 2, box["y"] + 40)
                page.mouse.down()
                page.mouse.move(box["x"] + x_for_tick(1200), box["y"] + 160, steps=8)
                page.mouse.up()
                page.wait_for_timeout(240)

            def drag_selection(delta_ticks: int, screenshot: str | None = None):
                start_x = box["x"] + x_for_tick(720)
                start_y = box["y"] + 31
                end_x = start_x + (delta_ticks / PPQ) * PX_PER_BEAT
                page.mouse.move(start_x, start_y)
                page.mouse.down()
                page.mouse.move(end_x, start_y, steps=10)
                page.wait_for_timeout(180)
                if screenshot:
                    page.screenshot(path=str(artifacts / screenshot), full_page=True)
                page.mouse.up()

            def track_by_name(saved, name):
                return next(track for track in saved["tracks"] if track["name"] == name)

            def state(saved):
                lead = track_by_name(saved, "Lead Vocal")
                keys = track_by_name(saved, "Keys")
                ref = track_by_name(saved, "Reference")
                return {
                    "vocal": [(n["start_ticks"], n["duration_ticks"], n["lyric"]) for n in lead["notes"]],
                    "midi": sorted((c["start_ticks"], c["duration_ticks"]) for c in keys.get("midi_clips", [])),
                    "audio": sorted((c["start_ticks"], c["duration_ticks"]) for c in ref.get("clips", [])),
                }

            original = {
                "vocal": [(480, 960, "你"), (1440, 480, "好")],
                "midi": [(240, 960)],
                "audio": [(960, 240)],
            }
            moved = {
                "vocal": [(240, 720, "你"), (1200, 240, "-"), (1440, 480, "好")],
                "midi": [(0, 960)],
                "audio": [(720, 240)],
            }

            select_range()
            # The vocal destination collides with the unselected 好 note. The
            # unified transaction must reject before any audio/MIDI clip splits or moves.
            drag_selection(960, "01_mixed_collision_ghost.png")
            page.wait_for_selector(".clip-tool-error", timeout=4000)
            assert "overlaps unselected notes" in page.locator(".clip-tool-error").inner_text()
            saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
            assert state(saved) == original

            # A valid far-left drag clamps once against the MIDI piece at tick 240,
            # so all three media types move together by -240 rather than clamping independently.
            drag_selection(-480, "02_mixed_move_ghost.png")
            wait_saved(base, project.id, lambda saved: state(saved) == moved)
            page.wait_for_timeout(250)
            page.screenshot(path=str(artifacts / "03_mixed_move_committed.png"), full_page=True)

            page.keyboard.press("Control+z")
            wait_saved(base, project.id, lambda saved: state(saved) == original)

            select_range()
            drag_selection(-480)
            wait_saved(base, project.id, lambda saved: state(saved) == moved)
            page.reload(wait_until="networkidle")
            page.wait_for_timeout(700)
            saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
            assert state(saved) == moved
            page.screenshot(path=str(artifacts / "04_mixed_move_reloaded.png"), full_page=True)

            unexpected_errors = [error for error in errors if "422 (Unprocessable Entity)" not in error and "status of 422" not in error]
            assert not unexpected_errors, unexpected_errors
            browser.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=4)
        except subprocess.TimeoutExpired:
            server.kill()


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_mixed_arrangement_range_duplicate_browser(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    data = tmp_path / "data"
    project = Project(title="Mixed Range Duplicate QA", ppq=PPQ)
    vocal = Track(name="Lead Vocal", type=TrackType.VOCAL)
    vocal.notes = [Note(start_ticks=480, duration_ticks=720, pitch=60, lyric="你")]
    midi = Track(name="Keys", type=TrackType.MIDI)
    midi_clip = MidiClip(start_ticks=240, duration_ticks=960, name="Keys part")
    midi_clip.notes = [MidiNote(start_ticks=0, duration_ticks=480, pitch=60, velocity=96)]
    midi.midi_clips = [midi_clip]
    audio = Track(name="Reference", type=TrackType.AUDIO)
    audio.clips = [AudioClip(path="missing.wav", start_ticks=960, duration_ticks=240, label="ref")]
    project.tracks.extend([vocal, midi, audio])
    store = ProjectStore(data / "projects")
    store.save(project)

    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(data)
    env["BDF_STUDIO_PORT"] = "8835"
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = "http://127.0.0.1:8835"
    artifacts = ROOT / "artifacts/e2e_screenshots/mixed_arrangement_range_duplicate_qa"
    try:
        wait_health(base)
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            page = browser.new_page(viewport={"width": 1400, "height": 900})
            errors = []
            page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
            page.goto(f"{base}/?qa=mixed-range-duplicate", wait_until="networkidle")
            page.wait_for_timeout(900)
            box = page.locator(".arrangement-view canvas").bounding_box()
            assert box
            artifacts.mkdir(parents=True, exist_ok=True)

            def select_range():
                page.mouse.move(box["x"] + x_for_tick(240) + 2, box["y"] + 40)
                page.mouse.down()
                page.mouse.move(box["x"] + x_for_tick(1200), box["y"] + 160, steps=8)
                page.mouse.up()
                page.wait_for_timeout(240)

            def duplicate_selection():
                page.mouse.click(box["x"] + x_for_tick(720), box["y"] + 41, button="right")
                page.get_by_role("button", name="Duplicate selected part").click()
                page.wait_for_timeout(350)

            def track_by_name(saved, name):
                return next(track for track in saved["tracks"] if track["name"] == name)

            def state(saved):
                lead = track_by_name(saved, "Lead Vocal")
                keys = track_by_name(saved, "Keys")
                ref = track_by_name(saved, "Reference")
                return {
                    "vocal": [(n["start_ticks"], n["duration_ticks"], n["lyric"]) for n in lead["notes"]],
                    "midi": sorted((c["start_ticks"], c["duration_ticks"]) for c in keys.get("midi_clips", [])),
                    "audio": sorted((c["start_ticks"], c["duration_ticks"]) for c in ref.get("clips", [])),
                }

            original = {
                "vocal": [(480, 720, "你")],
                "midi": [(240, 960)],
                "audio": [(960, 240)],
            }
            duplicated = {
                "vocal": [(480, 720, "你"), (1440, 720, "你")],
                "midi": [(240, 960), (1200, 960)],
                "audio": [(960, 240), (1920, 240)],
            }

            select_range()
            duplicate_selection()
            wait_saved(base, project.id, lambda saved: state(saved) == duplicated)
            page.screenshot(path=str(artifacts / "01_mixed_duplicate_committed.png"), full_page=True)

            # The whole mixed duplicate is one undo transaction across vocal and durable clips.
            page.keyboard.press("Control+z")
            wait_saved(base, project.id, lambda saved: state(saved) == original)

            # Redo, then a second duplicate of the original range collides with the
            # first pasted vocal notes. The rejection must happen before any media duplication.
            select_range()
            duplicate_selection()
            wait_saved(base, project.id, lambda saved: state(saved) == duplicated)
            select_range()
            duplicate_selection()
            page.wait_for_selector(".clip-tool-error", timeout=4000)
            assert "vocal duplicate destination overlaps existing notes" in page.locator(".clip-tool-error").inner_text()
            saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
            assert state(saved) == duplicated
            page.screenshot(path=str(artifacts / "02_mixed_duplicate_collision_atomic.png"), full_page=True)

            page.reload(wait_until="networkidle")
            page.wait_for_timeout(700)
            saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
            assert state(saved) == duplicated
            page.screenshot(path=str(artifacts / "03_mixed_duplicate_reloaded.png"), full_page=True)

            unexpected_errors = [error for error in errors if "422 (Unprocessable Entity)" not in error and "status of 422" not in error]
            assert not unexpected_errors, unexpected_errors
            browser.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=4)
        except subprocess.TimeoutExpired:
            server.kill()


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_multi_vocal_range_paste_atomic_browser(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    data = tmp_path / "data"
    project = Project(title="Multi Vocal Paste QA", ppq=PPQ)
    lead = Track(name="Lead Vocal", type=TrackType.VOCAL)
    lead.notes = [Note(start_ticks=480, duration_ticks=240, pitch=60, lyric="你")]
    harmony = Track(name="Harmony", type=TrackType.VOCAL)
    harmony.notes = [
        Note(start_ticks=120, duration_ticks=240, pitch=64, lyric="好"),
        Note(start_ticks=3000, duration_ticks=240, pitch=65, lyric="呀"),
    ]
    project.tracks.extend([lead, harmony])
    store = ProjectStore(data / "projects")
    store.save(project)

    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(data)
    env["BDF_STUDIO_PORT"] = "8836"
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = "http://127.0.0.1:8836"
    artifacts = ROOT / "artifacts/e2e_screenshots/multi_vocal_range_paste_qa"
    try:
        wait_health(base)
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            page = browser.new_page(viewport={"width": 1400, "height": 900})
            errors = []
            page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
            page.goto(f"{base}/?qa=multi-vocal-paste", wait_until="networkidle")
            page.wait_for_timeout(900)
            box = page.locator(".arrangement-view canvas").bounding_box()
            assert box
            artifacts.mkdir(parents=True, exist_ok=True)

            def select_range():
                page.mouse.move(box["x"] + x_for_tick(0) + 2, box["y"] + 40)
                page.mouse.down()
                page.mouse.move(box["x"] + x_for_tick(960), box["y"] + 110, steps=8)
                page.mouse.up()
                page.wait_for_timeout(240)

            def paste_at(ticks: int):
                page.mouse.click(box["x"] + x_for_tick(ticks), box["y"] + 41, button="right")
                page.get_by_role("button", name="Paste copied part at cursor").click()
                page.wait_for_timeout(350)

            def state(saved):
                return [
                    [(n["start_ticks"], n["duration_ticks"], n["lyric"]) for n in track["notes"]]
                    for track in saved["tracks"][:2]
                ]

            original = [
                [(480, 240, "你")],
                [(120, 240, "好"), (3000, 240, "呀")],
            ]
            pasted = [
                [(480, 240, "你"), (2280, 240, "你")],
                [(120, 240, "好"), (1920, 240, "好"), (3000, 240, "呀")],
            ]

            select_range()
            page.mouse.click(box["x"] + x_for_tick(480), box["y"] + 41, button="right")
            page.get_by_role("button", name="Copy selected part").click()
            page.wait_for_timeout(280)
            page.keyboard.press("Escape")

            paste_at(1920)
            wait_saved(base, project.id, lambda saved: state(saved) == pasted)
            page.screenshot(path=str(artifacts / "01_multi_vocal_paste_valid.png"), full_page=True)

            # Harmony's destination collides with its pre-existing 呀 blocker,
            # while Lead would be valid in isolation. The server-side multi-paste
            # transaction must prevent any partial Lead insertion.
            paste_at(3000)
            page.wait_for_selector(".clip-tool-error", timeout=4000)
            assert "overlaps existing notes" in page.locator(".clip-tool-error").inner_text()
            saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
            assert state(saved) == pasted
            page.screenshot(path=str(artifacts / "02_multi_vocal_paste_collision_atomic.png"), full_page=True)

            page.keyboard.press("Escape")
            page.keyboard.press("Control+z")
            wait_saved(base, project.id, lambda saved: state(saved) == original)
            paste_at(1920)
            wait_saved(base, project.id, lambda saved: state(saved) == pasted)
            page.reload(wait_until="networkidle")
            page.wait_for_timeout(700)
            saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
            assert state(saved) == pasted
            page.screenshot(path=str(artifacts / "03_multi_vocal_paste_reloaded.png"), full_page=True)

            unexpected_errors = [error for error in errors if "422 (Unprocessable Entity)" not in error and "status of 422" not in error]
            assert not unexpected_errors, unexpected_errors
            browser.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=4)
        except subprocess.TimeoutExpired:
            server.kill()


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_mixed_arrangement_range_paste_browser(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    data = tmp_path / "data"
    project = Project(title="Mixed Range Paste QA", ppq=PPQ)
    vocal = Track(name="Lead Vocal", type=TrackType.VOCAL)
    vocal.notes = [Note(start_ticks=480, duration_ticks=720, pitch=60, lyric="你")]
    midi = Track(name="Keys", type=TrackType.MIDI)
    midi_clip = MidiClip(start_ticks=240, duration_ticks=960, name="Keys part")
    midi_clip.notes = [MidiNote(start_ticks=0, duration_ticks=480, pitch=60, velocity=96)]
    midi.midi_clips = [midi_clip]
    audio = Track(name="Reference", type=TrackType.AUDIO)
    audio.clips = [AudioClip(path="missing.wav", start_ticks=960, duration_ticks=240, label="ref")]
    project.tracks.extend([vocal, midi, audio])
    store = ProjectStore(data / "projects")
    store.save(project)

    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(data)
    env["BDF_STUDIO_PORT"] = "8837"
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = "http://127.0.0.1:8837"
    artifacts = ROOT / "artifacts/e2e_screenshots/mixed_arrangement_range_paste_qa"
    try:
        wait_health(base)
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            page = browser.new_page(viewport={"width": 1400, "height": 900})
            errors = []
            page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
            page.goto(f"{base}/?qa=mixed-range-paste", wait_until="networkidle")
            page.wait_for_timeout(900)
            box = page.locator(".arrangement-view canvas").bounding_box()
            assert box
            artifacts.mkdir(parents=True, exist_ok=True)

            def select_range():
                page.mouse.move(box["x"] + x_for_tick(240) + 2, box["y"] + 40)
                page.mouse.down()
                page.mouse.move(box["x"] + x_for_tick(1200), box["y"] + 160, steps=8)
                page.mouse.up()
                page.wait_for_timeout(240)

            def paste_at(ticks: int):
                page.mouse.click(box["x"] + x_for_tick(ticks), box["y"] + 41, button="right")
                page.get_by_role("button", name="Paste copied part at cursor").click()
                page.wait_for_timeout(350)

            def track_by_name(saved, name):
                return next(track for track in saved["tracks"] if track["name"] == name)

            def state(saved):
                lead = track_by_name(saved, "Lead Vocal")
                keys = track_by_name(saved, "Keys")
                ref = track_by_name(saved, "Reference")
                return {
                    "vocal": [(n["start_ticks"], n["duration_ticks"], n["lyric"]) for n in lead["notes"]],
                    "midi": sorted((c["start_ticks"], c["duration_ticks"]) for c in keys.get("midi_clips", [])),
                    "audio": sorted((c["start_ticks"], c["duration_ticks"]) for c in ref.get("clips", [])),
                }

            original = {
                "vocal": [(480, 720, "你")],
                "midi": [(240, 960)],
                "audio": [(960, 240)],
            }
            pasted = {
                "vocal": [(480, 720, "你"), (2160, 720, "你")],
                "midi": [(240, 960), (1920, 960)],
                "audio": [(960, 240), (2640, 240)],
            }

            select_range()
            page.mouse.click(box["x"] + x_for_tick(720), box["y"] + 41, button="right")
            page.get_by_role("button", name="Copy selected part").click()
            page.wait_for_timeout(300)
            page.keyboard.press("Escape")

            paste_at(1920)
            wait_saved(base, project.id, lambda saved: state(saved) == pasted)
            page.screenshot(path=str(artifacts / "01_mixed_paste_committed.png"), full_page=True)

            # One undo removes the whole cross-type paste; redo restores it.
            page.keyboard.press("Control+z")
            wait_saved(base, project.id, lambda saved: state(saved) == original)
            page.keyboard.press("Control+y")
            wait_saved(base, project.id, lambda saved: state(saved) == pasted)

            # Repeating the paste at the same cursor collides on the vocal lane.
            # The atomic backend transaction must reject before adding any media clips.
            paste_at(1920)
            page.wait_for_selector(".clip-tool-error", timeout=4000)
            assert "vocal paste destination overlaps existing notes" in page.locator(".clip-tool-error").inner_text()
            saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
            assert state(saved) == pasted
            page.screenshot(path=str(artifacts / "02_mixed_paste_collision_atomic.png"), full_page=True)

            page.reload(wait_until="networkidle")
            page.wait_for_timeout(700)
            saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
            assert state(saved) == pasted
            page.screenshot(path=str(artifacts / "03_mixed_paste_reloaded.png"), full_page=True)

            unexpected_errors = [error for error in errors if "422 (Unprocessable Entity)" not in error and "status of 422" not in error]
            assert not unexpected_errors, unexpected_errors
            browser.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=4)
        except subprocess.TimeoutExpired:
            server.kill()

@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_vertical_vocal_arrangement_range_drag_move_browser(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    data = tmp_path / "data"
    project = Project(title="Vertical Vocal Range Move QA", ppq=PPQ)
    lead = Track(name="Lead Vocal", type=TrackType.VOCAL)
    lead.notes = [Note(start_ticks=480, duration_ticks=960, pitch=60, lyric="你")]
    harmony = Track(name="Harmony", type=TrackType.VOCAL)
    project.tracks.extend([lead, harmony])
    store = ProjectStore(data / "projects")
    store.save(project)

    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(data)
    env["BDF_STUDIO_PORT"] = "8838"
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = "http://127.0.0.1:8838"
    artifacts = ROOT / "artifacts/e2e_screenshots/vertical_vocal_range_move_qa"
    try:
        wait_health(base)
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            page = browser.new_page(viewport={"width": 1400, "height": 900})
            errors = []
            page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
            page.goto(f"{base}/?qa=vertical-vocal-range-move", wait_until="networkidle")
            page.wait_for_timeout(900)
            box = page.locator(".arrangement-view canvas").bounding_box()
            assert box
            artifacts.mkdir(parents=True, exist_ok=True)

            def select_range():
                page.mouse.move(box["x"] + x_for_tick(240), box["y"] + 30)
                page.mouse.down()
                page.mouse.move(box["x"] + x_for_tick(1200), box["y"] + 24, steps=8)
                page.mouse.up()
                page.wait_for_timeout(240)

            def notes_state(saved):
                return [
                    [(n["start_ticks"], n["duration_ticks"], n["lyric"]) for n in track["notes"]]
                    for track in saved["tracks"][:2]
                ]

            original = [[(480, 960, "你")], []]
            moved = [[(1200, 240, "-")], [(240, 720, "你")]]

            select_range()
            start_x = box["x"] + x_for_tick(720)
            start_y = box["y"] + 31
            end_x = start_x + (-240 / PPQ) * PX_PER_BEAT
            end_y = start_y + 68
            page.mouse.move(start_x, start_y)
            page.mouse.down()
            page.mouse.move(end_x, end_y, steps=10)
            page.wait_for_timeout(180)
            page.screenshot(path=str(artifacts / "01_vertical_move_ghost.png"), full_page=True)
            page.mouse.up()
            wait_saved(base, project.id, lambda saved: notes_state(saved) == moved)
            saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
            lead_clips = saved["tracks"][0].get("vocal_clips", [])
            harmony_clips = saved["tracks"][1].get("vocal_clips", [])
            assert [(clip["start_ticks"], clip["duration_ticks"]) for clip in lead_clips] == [(1200, 240)]
            assert [(clip["start_ticks"], clip["duration_ticks"]) for clip in harmony_clips] == [(240, 720)]
            assert saved["tracks"][0]["notes"][0].get("clip_id") == lead_clips[0]["id"]
            assert saved["tracks"][1]["notes"][0].get("clip_id") == harmony_clips[0]["id"]
            page.wait_for_timeout(250)
            page.screenshot(path=str(artifacts / "02_vertical_move_committed.png"), full_page=True)

            page.keyboard.press("Control+z")
            wait_saved(base, project.id, lambda saved: notes_state(saved) == original)

            select_range()
            page.mouse.move(start_x, start_y)
            page.mouse.down()
            page.mouse.move(end_x, end_y, steps=10)
            page.mouse.up()
            wait_saved(base, project.id, lambda saved: notes_state(saved) == moved)
            page.reload(wait_until="networkidle")
            page.wait_for_timeout(700)
            saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
            assert notes_state(saved) == moved
            page.screenshot(path=str(artifacts / "03_vertical_move_reloaded.png"), full_page=True)
            assert errors == []
            browser.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=4)
        except subprocess.TimeoutExpired:
            server.kill()

@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_vertical_mixed_arrangement_range_drag_move_browser(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    data = tmp_path / "data"
    project = Project(title="Vertical Mixed Range Move QA", ppq=PPQ)
    vocal1 = Track(name="Lead Vocal", type=TrackType.VOCAL)
    vocal1.notes = [Note(start_ticks=480, duration_ticks=480, pitch=60, lyric="你")]
    midi1 = Track(name="Keys 1", type=TrackType.MIDI)
    midi_clip = MidiClip(start_ticks=240, duration_ticks=720, name="Keys")
    midi_clip.notes = [MidiNote(start_ticks=0, duration_ticks=480, pitch=60, velocity=96)]
    midi1.midi_clips = [midi_clip]
    audio1 = Track(name="Audio 1", type=TrackType.AUDIO)
    audio1.clips = [AudioClip(path="missing.wav", start_ticks=480, duration_ticks=480, label="ref")]
    vocal2 = Track(name="Harmony Vocal", type=TrackType.VOCAL)
    midi2 = Track(name="Keys 2", type=TrackType.MIDI)
    audio2 = Track(name="Audio 2", type=TrackType.AUDIO)
    project.tracks.extend([vocal1, midi1, audio1, vocal2, midi2, audio2])
    store = ProjectStore(data / "projects")
    store.save(project)

    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(data)
    env["BDF_STUDIO_PORT"] = "8839"
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = "http://127.0.0.1:8839"
    artifacts = ROOT / "artifacts/e2e_screenshots/vertical_mixed_range_move_qa"
    try:
        wait_health(base)
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            page = browser.new_page(viewport={"width": 1400, "height": 900})
            errors = []
            page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
            page.goto(f"{base}/?qa=vertical-mixed-range-move", wait_until="networkidle")
            page.wait_for_timeout(900)
            box = page.locator(".arrangement-view canvas").bounding_box()
            assert box
            artifacts.mkdir(parents=True, exist_ok=True)

            def state(saved):
                return {
                    "vocal1": [(n["start_ticks"], n["duration_ticks"], n["lyric"]) for n in saved["tracks"][0]["notes"]],
                    "midi1": [(c["start_ticks"], c["duration_ticks"]) for c in saved["tracks"][1]["midi_clips"]],
                    "audio1": [(c["start_ticks"], c["duration_ticks"]) for c in saved["tracks"][2]["clips"]],
                    "vocal2": [(n["start_ticks"], n["duration_ticks"], n["lyric"]) for n in saved["tracks"][3]["notes"]],
                    "midi2": [(c["start_ticks"], c["duration_ticks"]) for c in saved["tracks"][4]["midi_clips"]],
                    "audio2": [(c["start_ticks"], c["duration_ticks"]) for c in saved["tracks"][5]["clips"]],
                }

            original = {
                "vocal1": [(480, 480, "你")],
                "midi1": [(240, 720)],
                "audio1": [(480, 480)],
                "vocal2": [],
                "midi2": [],
                "audio2": [],
            }
            moved = {
                "vocal1": [],
                "midi1": [],
                "audio1": [],
                "vocal2": [(480, 480, "你")],
                "midi2": [(240, 720)],
                "audio2": [(480, 480)],
            }

            page.mouse.move(box["x"] + x_for_tick(240), box["y"] + 30)
            page.mouse.down()
            page.mouse.move(box["x"] + x_for_tick(1200), box["y"] + 160, steps=8)
            page.mouse.up()
            page.wait_for_timeout(300)
            start_x = box["x"] + x_for_tick(720)
            start_y = box["y"] + 31
            end_y = start_y + 186
            page.mouse.move(start_x, start_y)
            page.mouse.down()
            page.mouse.move(start_x, end_y, steps=10)
            page.wait_for_timeout(180)
            page.screenshot(path=str(artifacts / "01_vertical_mixed_ghost.png"), full_page=True)
            page.mouse.up()
            wait_saved(base, project.id, lambda saved: state(saved) == moved)
            page.wait_for_timeout(250)
            page.screenshot(path=str(artifacts / "02_vertical_mixed_committed.png"), full_page=True)

            page.keyboard.press("Control+z")
            wait_saved(base, project.id, lambda saved: state(saved) == original)
            page.reload(wait_until="networkidle")
            page.wait_for_timeout(700)
            saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
            assert state(saved) == original

            page.mouse.move(box["x"] + x_for_tick(240), box["y"] + 30)
            page.mouse.down()
            page.mouse.move(box["x"] + x_for_tick(1200), box["y"] + 160, steps=8)
            page.mouse.up()
            page.wait_for_timeout(300)
            page.mouse.move(start_x, start_y)
            page.mouse.down()
            page.mouse.move(start_x, end_y, steps=10)
            page.mouse.up()
            wait_saved(base, project.id, lambda saved: state(saved) == moved)
            page.reload(wait_until="networkidle")
            page.wait_for_timeout(700)
            saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
            assert state(saved) == moved
            page.screenshot(path=str(artifacts / "03_vertical_mixed_reloaded.png"), full_page=True)
            assert errors == []
            browser.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=4)
        except subprocess.TimeoutExpired:
            server.kill()
