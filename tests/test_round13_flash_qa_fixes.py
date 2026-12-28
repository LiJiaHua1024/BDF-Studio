from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from bdf_studio.core.midi_clips import create_midi_track
from bdf_studio.core.models import MidiClip, MidiNote, Note, Project, Track, TrackType, VocalClip
from bdf_studio.core.project_store import ProjectStore
from tests.browser_utils import default_browser_executable

ROOT = Path(__file__).resolve().parent.parent
LABEL_WIDTH = 64
PX_PER_BEAT = 112
PPQ = 480


def _wait_health(base: str) -> None:
    deadline = time.time() + 12
    while time.time() < deadline:
        try:
            if httpx.get(f"{base}/api/health", timeout=0.5).status_code == 200:
                return
        except Exception:
            time.sleep(0.1)
    raise RuntimeError("server did not start")


def _wait_for(predicate, timeout: float = 8.0, interval: float = 0.12, message: str = "condition timed out"):
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        try:
            last = predicate()
            if last:
                return last
        except Exception as exc:
            last = exc
        time.sleep(interval)
    raise AssertionError(f"{message}; last={last}")


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_round13_merge_undo_tempo_escape_and_frozen_audio_editor_e2e(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path(os.environ.get("BDF_STUDIO_CHROME") or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    data = tmp_path / "data"
    store = ProjectStore(data / "projects")

    # Project 1: Vocal track with two contiguous notes for W13-01 merge -> undo, plus W13-06 Tempo BPM Escape.
    p1 = Project(title="Round 13 Merge Undo & Tempo QA", ppq=PPQ, bpm=120.0)
    vocal_track = Track(name="Lead", type=TrackType.VOCAL, language="en")
    vocal_clip = VocalClip(name="Verse", start_ticks=0, duration_ticks=1920)
    vocal_track.vocal_clips = [vocal_clip]
    vocal_track.notes = [
        Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="la", clip_id=vocal_clip.id),
        Note(start_ticks=480, duration_ticks=480, pitch=60, lyric="la", clip_id=vocal_clip.id),
    ]
    p1.tracks.append(vocal_track)
    store.save(p1)

    # Project 2: MIDI track with two sequential source clips for W13-04 + W13-05 frozen Audio Clip Editor checks.
    p2 = Project(title="Round 13 Frozen Audio Editor QA", ppq=PPQ, bpm=120.0)
    keys = create_midi_track(p2, "Keys")
    c1 = MidiClip(start_ticks=0, duration_ticks=960, name="Part A")
    c1.notes = [MidiNote(start_ticks=0, duration_ticks=480, pitch=60, velocity=100)]
    c2 = MidiClip(start_ticks=960, duration_ticks=960, name="Part B")
    c2.notes = [MidiNote(start_ticks=960, duration_ticks=480, pitch=64, velocity=100)]
    keys.midi_clips = [c1, c2]
    store.save(p2)

    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(data)
    env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    env["BDF_STUDIO_PORT"] = str(port)

    stdout_path = tmp_path / f"server-{port}.stdout.log"
    stderr_path = tmp_path / f"server-{port}.stderr.log"
    stdout = open(stdout_path, "w", encoding="utf-8")
    stderr = open(stderr_path, "w", encoding="utf-8")
    server = subprocess.Popen(
        [sys.executable, "-m", "bdf_studio.server.app"],
        cwd=ROOT,
        env=env,
        stdout=stdout,
        stderr=stderr,
    )
    base = f"http://127.0.0.1:{port}"
    http_422_urls: list[str] = []
    errors: list[str] = []

    def attach_probes(page):
        page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
        page.on("response", lambda resp: http_422_urls.append(resp.url) if resp.status == 422 else None)

    try:
        _wait_health(base)
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox"])
            try:
                # --- Part A: Project 1 (W13-01 & W13-06) ---
                ctx1 = browser.new_context(viewport={"width": 1360, "height": 880})
                page1 = ctx1.new_page()
                attach_probes(page1)
                page1.add_init_script(
                    f"localStorage.setItem('bdf_studio_ui_locale', 'en'); localStorage.setItem('bdf_studio_current_project_id', '{p1.id}');"
                )
                page1.goto(f"{base}/?round13-qa=part1", wait_until="networkidle")
                page1.wait_for_selector(".piano-roll-canvas", timeout=8000)

                # W13-01: Select all notes, merge via menu, wait for SSE settling, and undo back to 2 notes.
                page1.locator(".piano-roll-shell button[title*='Note Mover']").click()
                page1.keyboard.press("Control+a")
                page1.wait_for_selector(".piano-roll-shell .selection-count:has-text('2 selected')", timeout=4000)
                page1.get_by_label("Clip editor actions", exact=True).click()
                merge_btn = page1.locator(".v2-editor-actions-popover button", has_text="Merge notes")
                merge_btn.click()

                _wait_for(
                    lambda: len(httpx.get(f"{base}/api/projects/{p1.id}", timeout=1).json()["tracks"][0]["notes"]) == 1,
                    message="Merge notes did not persist 1 merged note",
                )
                page1.wait_for_timeout(350)
                undo_btn = page1.get_by_test_id("undo-button")
                assert not undo_btn.is_disabled(), "Undo button was wiped after mergeNotes + SSE delivery (W13-01)"
                undo_btn.click()
                _wait_for(
                    lambda: len(httpx.get(f"{base}/api/projects/{p1.id}", timeout=1).json()["tracks"][0]["notes"]) == 2,
                    message="Undo after Merge notes did not restore 2 notes (W13-01)",
                )

                # W13-06: Tempo BPM Escape reverts out-of-range ("999") and partial ("15") drafts cleanly.
                tempo = page1.get_by_label("Tempo BPM", exact=True)
                tempo.dblclick()
                tempo.press("Backspace")
                tempo.press_sequentially("999", delay=15)
                tempo.press("Escape")
                assert tempo.input_value() == "120"
                page1.wait_for_timeout(350)
                assert abs(httpx.get(f"{base}/api/projects/{p1.id}", timeout=1).json()["bpm"] - 120.0) < 1e-3

                tempo.dblclick()
                tempo.press("Backspace")
                tempo.press_sequentially("15", delay=15)
                tempo.press("Escape")
                assert tempo.input_value() == "120"
                page1.wait_for_timeout(450)
                assert abs(httpx.get(f"{base}/api/projects/{p1.id}", timeout=1).json()["bpm"] - 120.0) < 1e-3

                tempo.dblclick()
                tempo.press("Backspace")
                tempo.press_sequentially("90", delay=15)
                tempo.press("Enter")
                _wait_for(
                    lambda: abs(httpx.get(f"{base}/api/projects/{p1.id}", timeout=1).json()["bpm"] - 90.0) < 1e-3,
                    message="Valid Tempo BPM '90' + Enter did not persist",
                )
                ctx1.close()

                # --- Part B: Project 2 (W13-04 & W13-05) ---
                ctx2 = browser.new_context(viewport={"width": 1360, "height": 880})
                page2 = ctx2.new_page()
                attach_probes(page2)
                page2.add_init_script(
                    f"localStorage.setItem('bdf_studio_ui_locale', 'en'); localStorage.setItem('bdf_studio_current_project_id', '{p2.id}');"
                )
                page2.goto(f"{base}/?round13-qa=part2", wait_until="networkidle")
                page2.wait_for_selector(".arrangement-view canvas", timeout=8000)

                page2.locator(".track-menu-button").first.click()
                page2.wait_for_selector(".track-context-menu", timeout=3000)
                page2.get_by_role("menuitem", name="Freeze track", exact=True).click()
                _wait_for(
                    lambda: bool(httpx.get(f"{base}/api/projects/{p2.id}", timeout=1).json()["tracks"][0].get("frozen")),
                    timeout=12.0,
                    message="MIDI track freeze did not complete",
                )
                page2.wait_for_selector(".freeze-badge", timeout=4000)

                arrangement = page2.locator(".arrangement-view canvas").bounding_box()
                assert arrangement is not None
                page2.mouse.dblclick(arrangement["x"] + LABEL_WIDTH + 60, arrangement["y"] + 48)
                editor = page2.locator(".audio-clip-editor")
                editor.wait_for(state="visible", timeout=5000)

                # W13-05: Clip-mutating controls inside frozen Audio Clip Editor must all be disabled.
                assert editor.get_by_role("button", name="Normalize -3dB", exact=True).is_disabled()
                assert editor.get_by_role("button", name="Reverse", exact=True).is_disabled()
                assert editor.get_by_role("button", name="Analyze Tempo", exact=True).is_disabled()
                micro_applies = editor.locator(".v2-audio-micro-apply")
                assert micro_applies.count() == 2
                for idx in range(micro_applies.count()):
                    assert micro_applies.nth(idx).is_disabled()
                knob_inputs = editor.locator(".audio-knob-input-row input")
                assert knob_inputs.count() == 3
                for idx in range(knob_inputs.count()):
                    assert knob_inputs.nth(idx).is_disabled()
                assert editor.locator(".clip-warp-mode-select").is_disabled()
                warp_seg_buttons = editor.locator(".v2-audio-warp-card .segmented button")
                for idx in range(warp_seg_buttons.count()):
                    assert warp_seg_buttons.nth(idx).is_disabled()
                assert editor.locator(".clip-trim-flag").count() == 0

                editor.locator(".v2-audio-tools-trigger").click()
                popover = editor.locator(".v2-audio-tools-popover")
                popover.wait_for(state="visible", timeout=3000)
                popover_inputs = popover.locator("input")
                for idx in range(popover_inputs.count()):
                    assert popover_inputs.nth(idx).is_disabled()
                popover_buttons = popover.locator("button")
                for idx in range(popover_buttons.count()):
                    assert popover_buttons.nth(idx).is_disabled()
                editor.locator(".v2-audio-tools-trigger").click()

                # W13-04: Seeking in ruler across hidden second MIDI clip + Play/Pause keeps frozen Audio Clip Editor open.
                ruler_x_part_b = arrangement["x"] + LABEL_WIDTH + (1200 / PPQ) * PX_PER_BEAT
                page2.mouse.click(ruler_x_part_b, arrangement["y"] + 12)
                page2.wait_for_timeout(180)
                assert editor.is_visible(), "Frozen Audio Clip Editor closed after ruler seek into clip 2"

                page2.get_by_label("Play", exact=True).click()
                page2.wait_for_selector('button[aria-label="Pause"]', timeout=5000)
                page2.wait_for_timeout(150)
                page2.get_by_label("Pause", exact=True).click()
                page2.wait_for_selector('button[aria-label="Play"]', timeout=5000)
                ruler_x_mid = arrangement["x"] + LABEL_WIDTH + (720 / PPQ) * PX_PER_BEAT
                page2.mouse.click(ruler_x_mid, arrangement["y"] + 12)
                page2.wait_for_timeout(150)
                assert editor.is_visible(), "Frozen Audio Clip Editor closed after Play/Pause or second seek (W13-04)"

                assert http_422_urls == [], f"Unexpected 422 errors during Round 13 E2E: {http_422_urls}"
                assert errors == [], f"Unexpected console errors during Round 13 E2E: {errors}"
                ctx2.close()
            finally:
                browser.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=5)
        except subprocess.TimeoutExpired:
            server.kill()
        stdout.close()
        stderr.close()
