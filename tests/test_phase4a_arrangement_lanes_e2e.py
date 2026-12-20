"""Phase 4A: Real Chromium Playwright E2E tests for ArrangementView, TempoLane, and ChordLane.

Replaces static-regex coverage for Top 3 (ArrangementView ripple delete, undo, playhead clipping)
and Top 4 (TempoLane BPM clamp/edit, ChordLane creation/deletion without keyboard leak).
"""

from __future__ import annotations

import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from tests.browser_utils import default_browser_executable

_HTTP = httpx.Client(trust_env=False, timeout=20.0)


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _wait_health(base: str, timeout: float = 30.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            r = _HTTP.get(f"{base}/api/health", timeout=2.0)
            if r.status_code == 200:
                return
        except Exception:
            pass
        time.sleep(0.25)
    raise RuntimeError(f"server did not become healthy at {base}")


@pytest.fixture(scope="module")
def studio_server(tmp_path_factory: pytest.TempPathFactory):
    root = Path(__file__).resolve().parents[1]
    port = _free_port()
    base = f"{'http'}://127.0.0.1:{port}"
    data_dir = tmp_path_factory.mktemp("phase4a_e2e_data")
    env = {
        "BDF_STUDIO_DATA_DIR": str(data_dir),
        "OPENACE_DATA_DIR": str(data_dir),
        "BDF_STUDIO_HOST": "127.0.0.1",
        "BDF_STUDIO_PORT": str(port),
        "BDF_STUDIO_NO_BROWSER": "1",
        "BDF_STUDIO_DISABLE_LOCAL_CATALOG": "1",
        "BDF_STUDIO_CI_SYNTH_FIXTURE": "1",
        "PYTHONIOENCODING": "utf-8",
    }
    import os

    full_env = {**os.environ, **env}
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "bdf_studio.server.app:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--log-level",
            "warning",
        ],
        cwd=str(root),
        env=full_env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        _wait_health(base)
        yield base
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=8)
        except subprocess.TimeoutExpired:
            proc.kill()


def _open_project(page, base: str, pid: str) -> None:
    page.add_init_script(
        """
        window.localStorage.setItem('openace_ui_locale', 'en');
        window.localStorage.setItem('openace_first_run_welcome_dismissed_v1', '1');
        window.localStorage.setItem('openace_global_tracks', 'on');
        """
    )
    page.goto(f"{base}/?project={pid}", wait_until="domcontentloaded")
    page.locator(".transport-bar").wait_for(state="visible", timeout=20000)
    page.wait_for_timeout(450)


def _poll_project(base: str, pid: str, predicate, timeout: float = 8.0) -> dict:
    deadline = time.monotonic() + timeout
    last = {}
    while time.monotonic() < deadline:
        r = _HTTP.get(f"{base}/api/projects/{pid}")
        if r.status_code == 200:
            last = r.json()
            if predicate(last):
                return last
        time.sleep(0.2)
    raise AssertionError(f"condition not met within {timeout}s; last project={last}")


def test_tempo_lane_and_chord_lane_real_browser_e2e(studio_server: str):
    """TempoLane BPM clamp/edit + display range popover, and ChordLane create/delete without key leak."""
    playwright = pytest.importorskip("playwright.sync_api")
    base = studio_server

    project = _HTTP.post(f"{base}/api/projects", json={"title": "Phase4A Lanes E2E"}).json()
    pid = project["id"]
    tid = project["tracks"][0]["id"]
    _HTTP.post(
        f"{base}/api/projects/{pid}/tracks/{tid}/notes",
        json={"start_ticks": 480, "duration_ticks": 480, "pitch": 72, "lyric": "你"},
    ).raise_for_status()

    with playwright.sync_playwright() as p:
        browser = p.chromium.launch(
            executable_path=default_browser_executable(),
            headless=True,
            args=["--mute-audio"],
        )
        context = browser.new_context(viewport={"width": 1440, "height": 900})
        page = context.new_page()

        _open_project(page, base, pid)

        # --- 1. TempoLane: open context BPM input at tick 0, verify >360 clamp and valid commit ---
        tempo_canvas = page.locator(".tempo-lane canvas")
        tempo_canvas.wait_for(state="visible", timeout=10000)
        tbox = tempo_canvas.bounding_box()
        assert tbox is not None

        # Left-click on tempo lane right of LABEL_WIDTH (64) to create & select a tempo point
        page.mouse.click(tbox["x"] + 160, tbox["y"] + tbox["height"] * 0.5)
        tempo_editor = page.locator(".tempo-editor")
        tempo_editor.wait_for(state="visible", timeout=5000)
        bpm_input = tempo_editor.locator("input").nth(1)

        # Enter out-of-range BPM (999) and press Enter -> must clamp to 360 and persist
        bpm_input.fill("999")
        bpm_input.press("Enter")
        _poll_project(
            base,
            pid,
            lambda proj: any(abs(float(pt.get("bpm", 0)) - 360.0) < 0.01 for pt in (proj.get("tempo_map") or [])),
        )

        # Enter valid BPM (138) and press Enter -> must persist
        bpm_input.fill("138")
        bpm_input.press("Enter")
        _poll_project(
            base,
            pid,
            lambda proj: any(abs(float(pt.get("bpm", 0)) - 138.0) < 0.01 for pt in (proj.get("tempo_map") or [])),
        )

        # Open display range popover
        page.locator('.tempo-track-controls button[aria-label="Tempo display range"]').click()
        page.locator(".tempo-range-popover").wait_for(state="visible", timeout=5000)

        # --- 2. ChordLane: double-click to create clip, select, Delete without leaking to vocal notes ---
        chord_canvas = page.locator(".chord-lane canvas")
        chord_canvas.wait_for(state="visible", timeout=10000)
        cbox = chord_canvas.bounding_box()
        assert cbox is not None

        # Double-click on empty chord lane right of LABEL_WIDTH (64)
        click_x = cbox["x"] + 160
        click_y = cbox["y"] + cbox["height"] * 0.5
        page.mouse.dblclick(click_x, click_y)

        proj_with_chord = _poll_project(
            base, pid, lambda proj: len((proj.get("chord_track") or {}).get("clips") or []) == 1
        )
        initial_chords = len(proj_with_chord["chord_track"]["clips"][0]["chords"])
        assert initial_chords >= 2

        # Click the newly created chord clip to select a chord and open chord editor
        page.mouse.click(click_x + 12, click_y)
        page.locator(".chord-editor-panel").wait_for(state="visible", timeout=5000)

        # Press Delete -> must delete only the selected chord inside the clip, leaving vocal track note intact
        page.keyboard.press("Delete")
        proj_after_del = _poll_project(
            base,
            pid,
            lambda proj: len((proj.get("chord_track") or {}).get("clips")[0]["chords"]) == initial_chords - 1,
        )
        assert len(proj_after_del["chord_track"]["clips"][0]["chords"]) == initial_chords - 1
        vocal_notes = proj_after_del["tracks"][0]["notes"]
        assert len(vocal_notes) == 1 and vocal_notes[0]["lyric"] == "你"

        browser.close()


def test_arrangement_view_real_browser_ripple_delete_and_undo(studio_server: str):
    """ArrangementView cross-track ripple delete via real context menu + Ctrl+Z Undo persistence."""
    playwright = pytest.importorskip("playwright.sync_api")
    base = studio_server

    project = _HTTP.post(f"{base}/api/projects", json={"title": "Phase4A Arrangement E2E"}).json()
    pid = project["id"]
    vocal_tid = project["tracks"][0]["id"]
    _HTTP.post(
        f"{base}/api/projects/{pid}/tracks/{vocal_tid}/notes",
        json={"start_ticks": 2400, "duration_ticks": 480, "pitch": 72, "lyric": "你"},
    ).raise_for_status()

    audio_track = _HTTP.post(
        f"{base}/api/projects/{pid}/tracks",
        json={"name": "Guitar", "type": "audio"},
    ).json()
    audio_tid = audio_track["id"]

    # Seed two audio clips on the audio track: [0..960] and [1920..2880]
    proj = _HTTP.get(f"{base}/api/projects/{pid}").json()
    for tr in proj["tracks"]:
        if tr["id"] == audio_tid:
            tr["clips"] = [
                {
                    "id": "clip-1",
                    "label": "IntroClip",
                    "path": "intro.wav",
                    "start_ticks": 0,
                    "duration_ticks": 960,
                },
                {
                    "id": "clip-2",
                    "label": "VerseClip",
                    "path": "verse.wav",
                    "start_ticks": 1920,
                    "duration_ticks": 960,
                },
            ]
    _HTTP.put(f"{base}/api/projects/{pid}", json=proj).raise_for_status()

    with playwright.sync_playwright() as p:
        browser = p.chromium.launch(
            executable_path=default_browser_executable(),
            headless=True,
            args=["--mute-audio"],
        )
        context = browser.new_context(viewport={"width": 1440, "height": 900})
        page = context.new_page()

        _open_project(page, base, pid)

        arr_canvas = page.locator(".arrangement-view canvas")
        arr_canvas.wait_for(state="visible", timeout=10000)
        abox = arr_canvas.bounding_box()
        assert abox is not None

        # Verify playhead overlay never intrudes into LABEL_WIDTH (64px)
        playhead = page.locator(".arrangement-playhead-overlay")
        if playhead.is_visible():
            pbox = playhead.bounding_box()
            assert pbox is not None and pbox["x"] >= abox["x"] + 63.0

        # Right-click clip-1 on track index 1 (LABEL_WIDTH=64, RULER_HEIGHT=24, ROW_HEIGHT=62)
        clip1_x = abox["x"] + 64 + 40
        clip1_y = abox["y"] + 24 + 62 + 31
        page.mouse.click(clip1_x, clip1_y, button="right")

        ctx_menu = page.locator(".arrangement-context-menu")
        ctx_menu.wait_for(state="visible", timeout=5000)
        ripple_btn = ctx_menu.get_by_role("button", name="Ripple delete across tracks")
        ripple_btn.wait_for(state="visible", timeout=5000)
        ripple_btn.click()

        # Verify clip-1 removed, clip-2 shifted 1920 -> 960, vocal note shifted 2400 -> 1440
        def _after_ripple(pr: dict) -> bool:
            atr = next((t for t in pr["tracks"] if t["id"] == audio_tid), None)
            vtr = next((t for t in pr["tracks"] if t["id"] == vocal_tid), None)
            if not atr or not vtr:
                return False
            clips = atr.get("clips") or []
            notes = vtr.get("notes") or []
            return (
                len(clips) == 1
                and clips[0]["id"] == "clip-2"
                and clips[0]["start_ticks"] == 960
                and len(notes) == 1
                and notes[0]["start_ticks"] == 1440
            )

        _poll_project(base, pid, _after_ripple)

        # Press Ctrl+Z -> must undo cross-track ripple delete and restore all positions
        page.keyboard.press("Control+z")

        def _after_undo(pr: dict) -> bool:
            atr = next((t for t in pr["tracks"] if t["id"] == audio_tid), None)
            vtr = next((t for t in pr["tracks"] if t["id"] == vocal_tid), None)
            if not atr or not vtr:
                return False
            clips = atr.get("clips") or []
            notes = vtr.get("notes") or []
            by_id = {c["id"]: c["start_ticks"] for c in clips}
            return (
                by_id.get("clip-1") == 0
                and by_id.get("clip-2") == 1920
                and len(notes) == 1
                and notes[0]["start_ticks"] == 2400
            )

        _poll_project(base, pid, _after_undo)

        browser.close()
