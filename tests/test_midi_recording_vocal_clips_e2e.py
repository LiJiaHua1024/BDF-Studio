import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from tests.browser_utils import default_browser_executable, loopback_auth_headers

ROOT = Path(__file__).resolve().parent.parent
ARTIFACTS = ROOT / "artifacts/e2e_screenshots/midi_recording_vocal_clips_qa"


def wait_health(base: str):
    deadline = time.time() + 10
    while time.time() < deadline:
        try:
            if httpx.get(f"{base}/api/health", timeout=0.5, headers=loopback_auth_headers()).status_code == 200:
                return
        except Exception:
            time.sleep(0.1)
    raise RuntimeError("server did not start")


def empty_automation():
    return {"pitch_cents": [], "dynamic": [], "air": [], "falsetto": [], "tension": [], "energy": [], "volume": [], "pan": []}


def note(note_id, start, duration, clip_id=None):
    return {
        "id": note_id,
        "start_ticks": start,
        "duration_ticks": duration,
        "pitch": 60,
        "lyric": "",
        "language": None,
        "velocity": 90,
        "phonemes": [],
        "pitch_curve": [],
        "pitch_snap_first": True,
        "pitch_modulation": 1,
        "vibrato": None,
        "techniques": [],
        "clip_id": clip_id,
    }


def vocal_clip(clip_id, start, duration):
    return {
        "id": clip_id,
        "name": "Vocal Clip",
        "start_ticks": start,
        "duration_ticks": duration,
        "disabled": False,
        "color": None,
        "automation": empty_automation(),
    }


def start_server(tmp_path):
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(tmp_path / "data")
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    env["BDF_STUDIO_PORT"] = str(port)
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return server, f"http://127.0.0.1:{port}"


def saved_project(base, project_id):
    return httpx.get(f"{base}/api/projects/{project_id}", headers=loopback_auth_headers()).json()


def wait_for_saved(base, project_id, predicate, timeout=6):
    deadline = time.time() + timeout
    current = saved_project(base, project_id)
    while time.time() < deadline:
        current = saved_project(base, project_id)
        if predicate(current):
            return current
        time.sleep(0.2)
    raise AssertionError("project did not reach expected saved state")


def ensure_virtual_keyboard(page):
    if not page.locator(".virtual-midi-toggle.active").count():
        page.keyboard.press("/")
        page.wait_for_timeout(120)


def record_one_note(page, hold_ms=320):
    page.keyboard.press("r")
    if page.locator(".record-choice-popover").count():
        page.locator(".record-choice-popover button", has_text="MIDI").click()
    page.wait_for_selector(".record-toggle.active", timeout=4000)
    page.keyboard.down("a")
    page.wait_for_timeout(hold_ms)
    page.keyboard.up("a")
    page.wait_for_timeout(80)
    page.keyboard.press("r")
    page.wait_for_timeout(160)
    assert page.locator(".record-toggle.active").count() == 0
    assert page.locator(".play-button.playing").count() == 0


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_midi_recording_creates_merges_and_collides_with_durable_vocal_clips(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")
    server, base = start_server(tmp_path)
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    try:
        wait_health(base)
        project = httpx.post(f"{base}/api/projects", json={"title": "MIDI Vocal Clip QA"}, headers=loopback_auth_headers()).json()
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--autoplay-policy=no-user-gesture-required", "--mute-audio"])
            page = browser.new_page(viewport={"width": 1400, "height": 900})
            errors = []
            page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
            page.add_init_script("""
              window.localStorage.setItem('bdf_studio_record_precount_bars','0');
              window.localStorage.setItem('bdf_studio_record_auto_punch','off');
              window.localStorage.setItem('bdf_studio_record_latency_comp_ms','0');
            """)
            page.goto(base + "/?qa=midi-vocal-clips", wait_until="networkidle")
            page.wait_for_selector(".record-toggle")
            ensure_virtual_keyboard(page)

            record_one_note(page)
            saved = wait_for_saved(base, project["id"], lambda current: bool(current["tracks"][0].get("notes")))
            track = saved["tracks"][0]
            assert len(track["notes"]) == 1
            assert len(track.get("vocal_clips", [])) == 1
            clip = track["vocal_clips"][0]
            recorded = track["notes"][0]
            assert recorded["clip_id"] == clip["id"]
            assert clip["start_ticks"] == recorded["start_ticks"]
            assert clip["duration_ticks"] == recorded["duration_ticks"]
            page.screenshot(path=str(ARTIFACTS / "01_recorded_take_has_durable_clip.png"))

            page.keyboard.press("Control+z")
            wait_for_saved(base, project["id"], lambda current: not current["tracks"][0].get("notes"))
            assert saved_project(base, project["id"])["tracks"][0].get("vocal_clips", []) == []

            # An empty enabled durable clip owns empty space inside its shell: a non-overlapping
            # recording wholly inside it merges into that clip instead of overlapping the shell.
            saved = saved_project(base, project["id"])
            track = saved["tracks"][0]
            track["vocal_clips"] = [vocal_clip("clip_existing", 0, 3840)]
            track["notes"] = []
            response = httpx.put(f"{base}/api/projects/{project['id']}", json=saved, headers=loopback_auth_headers())
            assert response.status_code == 200, response.text
            page.reload(wait_until="networkidle")
            page.wait_for_selector(".record-toggle")
            ensure_virtual_keyboard(page)
            record_one_note(page)
            saved = wait_for_saved(base, project["id"], lambda current: bool(current["tracks"][0].get("notes")))
            track = saved["tracks"][0]
            assert len(saved["tracks"]) == 1
            assert len(track.get("vocal_clips", [])) == 1
            assert track["vocal_clips"][0]["id"] == "clip_existing"
            assert track["notes"][0]["clip_id"] == "clip_existing"
            page.screenshot(path=str(ARTIFACTS / "02_clear_space_merges_inside_existing_clip.png"))

            # A take whose union crosses even an empty durable clip boundary is not allowed
            # to overlap or silently extend that shell. It is preserved as a separate take track.
            saved = saved_project(base, project["id"])
            track = saved["tracks"][0]
            track["vocal_clips"] = [vocal_clip("clip_boundary", 0, 480)]
            track["notes"] = []
            response = httpx.put(f"{base}/api/projects/{project['id']}", json=saved, headers=loopback_auth_headers())
            assert response.status_code == 200, response.text
            page.reload(wait_until="networkidle")
            page.wait_for_selector(".record-toggle")
            ensure_virtual_keyboard(page)
            record_one_note(page, hold_ms=1400)
            saved = wait_for_saved(base, project["id"], lambda current: len(current["tracks"]) >= 2 and bool(current["tracks"][-1].get("notes")))
            assert len(saved["tracks"]) == 2
            boundary_source, boundary_take = saved["tracks"]
            assert boundary_source.get("notes", []) == []
            assert boundary_source["vocal_clips"][0]["id"] == "clip_boundary"
            assert boundary_source["vocal_clips"][0]["duration_ticks"] == 480
            assert len(boundary_take.get("vocal_clips", [])) == 1
            assert boundary_take["notes"][0]["clip_id"] == boundary_take["vocal_clips"][0]["id"]
            page.screenshot(path=str(ARTIFACTS / "03_clip_boundary_crossing_uses_take_track.png"))

            # If the new performance overlaps existing notes, preserve the take on a separate
            # vocal track, but that take must still be a real durable vocal clip immediately.
            saved = saved_project(base, project["id"])
            saved["tracks"] = saved["tracks"][:1]
            track = saved["tracks"][0]
            track["vocal_clips"] = [vocal_clip("clip_existing", 0, 3840)]
            track["notes"] = [note("existing_note", 0, 960, "clip_existing")]
            response = httpx.put(f"{base}/api/projects/{project['id']}", json=saved, headers=loopback_auth_headers())
            assert response.status_code == 200, response.text
            page.reload(wait_until="networkidle")
            page.wait_for_selector(".record-toggle")
            ensure_virtual_keyboard(page)
            record_one_note(page)
            saved = wait_for_saved(base, project["id"], lambda current: len(current["tracks"]) >= 2 and bool(current["tracks"][-1].get("notes")))
            assert len(saved["tracks"]) == 2
            original, take = saved["tracks"]
            assert len(original.get("vocal_clips", [])) == 1
            assert original["notes"][0]["clip_id"] == "clip_existing"
            assert len(take.get("vocal_clips", [])) == 1
            assert len(take["notes"]) == 1
            take_clip = take["vocal_clips"][0]
            take_note = take["notes"][0]
            assert take_note["clip_id"] == take_clip["id"]
            assert take_clip["start_ticks"] == take_note["start_ticks"]
            assert take_clip["duration_ticks"] == take_note["duration_ticks"]
            page.screenshot(path=str(ARTIFACTS / "04_overlapping_take_track_has_durable_clip.png"))

            page.reload(wait_until="networkidle")
            page.wait_for_selector(".record-toggle", timeout=8000)
            reloaded = saved_project(base, project["id"])
            assert reloaded["tracks"][-1]["notes"][0]["clip_id"] == reloaded["tracks"][-1]["vocal_clips"][0]["id"]
            page.screenshot(path=str(ARTIFACTS / "05_reload_preserves_membership.png"))
            assert errors == []
            browser.close()
    finally:
        server.kill()
        server.wait(timeout=5)
