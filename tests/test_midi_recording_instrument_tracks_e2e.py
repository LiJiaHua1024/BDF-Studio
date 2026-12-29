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
ARTIFACTS = ROOT / "artifacts/e2e_screenshots/midi_recording_instrument_qa"


def wait_health(base: str):
    deadline = time.time() + 10
    while time.time() < deadline:
        try:
            if httpx.get(f"{base}/api/health", timeout=0.5, headers=loopback_auth_headers()).status_code == 200:
                return
        except Exception:
            time.sleep(0.1)
    raise RuntimeError("server did not start")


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
    while time.time() < deadline:
        current = saved_project(base, project_id)
        if predicate(current):
            return current
        time.sleep(0.2)
    raise AssertionError("project did not reach expected saved state")


def put_single_track(base, project, track_patch):
    saved = saved_project(base, project["id"])
    track = saved["tracks"][0]
    track.update(track_patch)
    response = httpx.put(f"{base}/api/projects/{project['id']}", json=saved, headers=loopback_auth_headers())
    assert response.status_code == 200, response.text


def midi_clip(clip_id, start, duration, notes=None, name="MIDI Clip"):
    return {
        "id": clip_id,
        "name": name,
        "start_ticks": start,
        "duration_ticks": duration,
        "notes": notes or [],
        "controller_curves": {},
        "disabled": False,
        "color": None,
        "fade_in_ticks": 0,
        "fade_out_ticks": 0,
    }


def midi_note(note_id, start, duration, pitch=60):
    return {"id": note_id, "start_ticks": start, "duration_ticks": duration, "pitch": pitch, "velocity": 90, "articulation": "smart"}


def ensure_virtual_keyboard(page):
    if not page.locator(".virtual-midi-toggle.active").count():
        page.keyboard.press("/")
        page.wait_for_timeout(120)


def record_chord(page, overlap_ms=220):
    page.keyboard.press("r")
    assert page.locator(".record-choice-popover").count() == 0, "typed MIDI-capable tracks must record MIDI directly"
    page.wait_for_selector(".record-toggle.active", timeout=4000)
    page.keyboard.down("a")
    page.wait_for_timeout(90)
    page.keyboard.down("s")
    page.wait_for_timeout(overlap_ms)
    page.keyboard.up("a")
    page.wait_for_timeout(90)
    page.keyboard.up("s")
    page.wait_for_timeout(80)
    page.keyboard.press("r")
    page.wait_for_timeout(180)
    assert page.locator(".record-toggle.active").count() == 0
    assert page.locator(".play-button.playing").count() == 0


def reload_ready(page):
    page.reload(wait_until="networkidle")
    page.wait_for_selector(".record-toggle")
    ensure_virtual_keyboard(page)


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_midi_recording_on_midi_and_ai_instrument_tracks(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")
    server, base = start_server(tmp_path)
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    try:
        wait_health(base)
        project = httpx.post(f"{base}/api/projects", json={"title": "Instrument MIDI Recording QA"}, headers=loopback_auth_headers()).json()
        put_single_track(base, project, {"type": "midi", "notes": [], "clips": [], "vocal_clips": [], "midi_clips": []})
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
            page.goto(base + "/?qa=midi-instrument-recording", wait_until="networkidle")
            page.wait_for_selector(".record-toggle")
            ensure_virtual_keyboard(page)

            # A non-source MIDI track records real overlapping polyphony into one exact durable clip.
            record_chord(page)
            saved = wait_for_saved(base, project["id"], lambda current: bool(current["tracks"][0].get("midi_clips")))
            track = saved["tracks"][0]
            assert track.get("notes", []) == []
            assert len(track["midi_clips"]) == 1
            clip = track["midi_clips"][0]
            assert len(clip["notes"]) == 2
            ranges = [(clip["start_ticks"] + note["start_ticks"], clip["start_ticks"] + note["start_ticks"] + note["duration_ticks"]) for note in clip["notes"]]
            assert clip["start_ticks"] == min(start for start, _end in ranges)
            assert clip["start_ticks"] + clip["duration_ticks"] == max(end for _start, end in ranges)
            first, second = sorted(ranges)
            assert second[0] < first[1], "polyphonic overlap was incorrectly collapsed on a MIDI track"
            page.keyboard.press("m")
            page.wait_for_selector(".mixer-panel", timeout=4000)
            # Stage 4A moved MIDI/audio input settings into the strip's "Input" popover.
            page.locator(f'.mixer-strip[data-track-id="{track["id"]}"] .channel-io-btn').click()
            page.wait_for_selector(".mixer-panel .channel-io-popover", timeout=3000)
            assert page.locator(".mixer-panel .midi-input").count() >= 1
            assert page.locator(".mixer-panel .midi-monitor").count() >= 1
            assert page.locator(".mixer-panel .audio-input").count() == 0
            page.screenshot(path=str(ARTIFACTS / "01_midi_track_polyphonic_clip_mixer.png"))

            page.keyboard.press("m")
            page.keyboard.press("Control+z")
            wait_for_saved(base, project["id"], lambda current: not current["tracks"][0].get("midi_clips"))

            # A wholly contained take merges into an empty enabled clip and becomes clip-local content.
            put_single_track(base, project, {"type": "midi", "notes": [], "clips": [], "vocal_clips": [], "midi_clips": [midi_clip("clip_existing", 0, 3840)]})
            reload_ready(page)
            record_chord(page, overlap_ms=120)
            saved = wait_for_saved(base, project["id"], lambda current: bool((current["tracks"][0].get("midi_clips") or [{}])[0].get("notes")))
            track = saved["tracks"][0]
            assert len(track["midi_clips"]) == 1
            clip = track["midi_clips"][0]
            assert clip["id"] == "clip_existing"
            assert clip["duration_ticks"] == 3840
            assert len(clip["notes"]) == 2
            assert all(note["start_ticks"] >= 0 and note["start_ticks"] + note["duration_ticks"] <= clip["duration_ticks"] for note in clip["notes"])
            page.screenshot(path=str(ARTIFACTS / "02_empty_clip_merge_clip_local_notes.png"))

            # Boundary-crossing recording is deterministic: it creates a new overlapping durable
            # MIDI clip instead of mutating or silently extending the existing clip.
            put_single_track(base, project, {"type": "midi", "notes": [], "clips": [], "vocal_clips": [], "midi_clips": [midi_clip("clip_existing", 0, 480, [midi_note("existing_note", 0, 480)])]})
            reload_ready(page)
            page.keyboard.press("r")
            page.wait_for_selector(".record-toggle.active", timeout=4000)
            page.keyboard.down("a")
            page.wait_for_timeout(1400)
            page.keyboard.up("a")
            page.keyboard.press("r")
            page.wait_for_timeout(180)
            saved = wait_for_saved(base, project["id"], lambda current: len(current["tracks"][0].get("midi_clips", [])) >= 2)
            track = saved["tracks"][0]
            assert len(saved["tracks"]) == 1
            assert len(track["midi_clips"]) == 2
            original = next(item for item in track["midi_clips"] if item["id"] == "clip_existing")
            recorded = next(item for item in track["midi_clips"] if item["id"] != "clip_existing")
            assert original["duration_ticks"] == 480
            assert original["notes"] == [midi_note("existing_note", 0, 480)]
            recorded_end = recorded["start_ticks"] + recorded["duration_ticks"]
            assert recorded["start_ticks"] < 480 < recorded_end
            assert len(recorded["notes"]) == 1
            page.screenshot(path=str(ARTIFACTS / "03_boundary_crossing_overlapping_durable_clips.png"))

            # AI instrument tracks use the same real recording engine and produce instrument-named clips.
            put_single_track(base, project, {"type": "ai_instrument", "instrument_name": "violin", "instrument_backend": "midi-ddsp", "midi_program": 40, "notes": [], "clips": [], "vocal_clips": [], "midi_clips": []})
            reload_ready(page)
            record_chord(page, overlap_ms=120)
            saved = wait_for_saved(base, project["id"], lambda current: bool(current["tracks"][0].get("midi_clips")))
            track = saved["tracks"][0]
            assert track["type"] == "ai_instrument"
            assert len(track["midi_clips"]) == 1
            assert track["midi_clips"][0]["name"] == "Instrument Clip"
            assert len(track["midi_clips"][0]["notes"]) == 2
            page.screenshot(path=str(ARTIFACTS / "04_ai_instrument_recorded_clip.png"))

            page.reload(wait_until="networkidle")
            page.wait_for_selector(".record-toggle", timeout=8000)
            reloaded = saved_project(base, project["id"])
            assert len(reloaded["tracks"][0]["midi_clips"]) == 1
            assert len(reloaded["tracks"][0]["midi_clips"][0]["notes"]) == 2
            page.screenshot(path=str(ARTIFACTS / "05_reload_persists_instrument_clip.png"))
            assert errors == []
            browser.close()
    finally:
        server.kill()
        server.wait(timeout=5)

@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_auto_punch_midi_recording_on_instrument_track(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")
    server, base = start_server(tmp_path)
    try:
        wait_health(base)
        project = httpx.post(f"{base}/api/projects", json={"title": "Instrument MIDI Punch QA"}, headers=loopback_auth_headers()).json()
        project["metadata"] = {"playback_loop": {"start": 1920, "end": 3840, "enabled": True}}
        response = httpx.put(f"{base}/api/projects/{project['id']}", json=project, headers=loopback_auth_headers())
        assert response.status_code == 200, response.text
        put_single_track(base, project, {"type": "midi", "notes": [], "clips": [], "vocal_clips": [], "midi_clips": []})
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--autoplay-policy=no-user-gesture-required", "--mute-audio"])
            page = browser.new_page(viewport={"width": 1400, "height": 900})
            errors = []
            page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
            page.add_init_script("""
              window.localStorage.setItem('bdf_studio_record_precount_bars','0');
              window.localStorage.setItem('bdf_studio_record_auto_punch','on');
              window.localStorage.setItem('bdf_studio_record_latency_comp_ms','0');
            """)
            page.goto(base + "/?qa=instrument-punch", wait_until="networkidle")
            page.wait_for_selector(".record-toggle")
            ensure_virtual_keyboard(page)
            page.keyboard.press("r")
            page.wait_for_selector(".record-toggle.active", timeout=4000)
            page.wait_for_timeout(950)
            page.keyboard.down("a")
            deadline = time.time() + 6
            while time.time() < deadline and page.locator(".record-toggle.active").count():
                page.wait_for_timeout(100)
            assert page.locator(".record-toggle.active").count() == 0
            assert page.locator(".play-button.playing").count() == 1, "instrument MIDI punch-out incorrectly stopped playback"
            page.keyboard.up("a")
            saved = wait_for_saved(base, project["id"], lambda current: bool(current["tracks"][0].get("midi_clips")))
            clip = saved["tracks"][0]["midi_clips"][0]
            assert clip["start_ticks"] == 1920
            assert clip["duration_ticks"] == 1920
            assert len(clip["notes"]) == 1
            assert clip["notes"][0]["start_ticks"] == 0
            assert clip["notes"][0]["duration_ticks"] == 1920
            page.screenshot(path=str(ARTIFACTS / "06_auto_punch_instrument_exact_clip.png"))
            page.locator("button[title='Stop']").click()
            assert errors == []
            browser.close()
    finally:
        server.kill()
        server.wait(timeout=5)
