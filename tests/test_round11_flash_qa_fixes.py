from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
import types
from pathlib import Path

import httpx
import pytest

import bdf_studio.cli as cli
import bdf_studio.core.editing as editing
from bdf_studio.core.demo_projects import build_studio_demo_project
from bdf_studio.core.models import Note, Phoneme, Project, Track, TrackType
from bdf_studio.core.phonemes import ensure_ordered_note_phonemes
from bdf_studio.core.project_store import ProjectStore
from tests.browser_utils import default_browser_executable

ROOT = Path(__file__).resolve().parent.parent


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


def test_validate_project_summary_and_cli_add_note_support_melisma_and_rest_notes(tmp_path, monkeypatch):
    demo = build_studio_demo_project()
    summary, _ = editing.validate_project_summary(demo)
    assert summary["project"] == demo.id
    assert any(row["notes"] > 0 for row in summary["tracks"])

    store = ProjectStore(tmp_path / "projects")
    project = store.create("CLI Melisma QA")
    vocal = project.tracks[0]
    vocal.add_note(Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="啊"))
    store.save(project)

    monkeypatch.setattr(cli, "DATA", tmp_path)
    monkeypatch.setattr(cli, "notify_web", lambda *_: None)
    monkeypatch.setattr(cli, "emit", lambda payload: None)
    cli.cmd_add_note(
        types.SimpleNamespace(
            project=project.id,
            track=vocal.id,
            start=480,
            duration=480,
            pitch=62,
            lyric="-",
            velocity=90,
        )
    )
    reloaded = store.get(project.id)
    assert [note.lyric for note in reloaded.track(vocal.id).notes] == ["啊", "-"]
    assert reloaded.track(vocal.id).notes[1].phonemes


def test_split_and_merge_notes_support_flexible_japanese_diffsinger_and_empty_melisma():
    project = Project(title="Flexible Split & Merge QA")
    track = Track(name="JA DS", type=TrackType.VOCAL, language="ja", vocal_engine="diffsinger")
    project.add_track(track)
    note = Note(
        id="n_flex",
        start_ticks=0,
        duration_ticks=960,
        pitch=60,
        lyric="か",
        phonemes=[
            Phoneme(symbol="k", start_ms=-35.0, duration_ms=55.0, is_vowel=False, locked=True),
            Phoneme(symbol="a", start_ms=20.0, duration_ms=980.0, is_vowel=True, locked=True),
        ],
    )
    track.add_note(note)
    editing.validate_project(project)

    left, right = editing.split_note_object(project, track, note, 480)
    assert left.duration_ticks == 480
    assert right.duration_ticks == 480
    assert right.lyric == "-"
    # Pure split_note_object must not mutate the original note's start/duration or track.notes
    assert len(track.notes) == 1

    track.notes = [left, right]
    merged = editing.merge_notes(project, track.id, [left.id, right.id])
    assert merged.duration_ticks == 960
    assert merged.lyric == "か"

    # Splitting an imported unpopulated '-' continuation note resolves from track context safely
    melisma_project = Project(title="Unpopulated Melisma Split QA")
    mel_track = Track(name="Vocal", type=TrackType.VOCAL, language="zh")
    melisma_project.add_track(mel_track)
    sung = Note(id="m1", start_ticks=0, duration_ticks=480, pitch=60, lyric="啊")
    cont = Note(id="m2", start_ticks=480, duration_ticks=480, pitch=60, lyric="-")
    mel_track.notes = [sung, cont]
    cont_left, cont_right = editing.split_note_object(melisma_project, mel_track, cont, 720)
    assert cont_left.duration_ticks == 240
    assert cont_right.duration_ticks == 240
    assert cont.phonemes == []


def test_update_note_shorten_keeps_locked_phonemes_contiguous_without_overlaps():
    project = Project(title="Locked Phoneme Rescale QA", bpm=120.0, ppq=480)
    track = Track(name="EN Vocal", type=TrackType.VOCAL, language="en")
    project.add_track(track)
    note = Note(
        id="n_locked",
        start_ticks=0,
        duration_ticks=480,
        pitch=60,
        lyric="sing",
        phonemes=[
            Phoneme(symbol="s", start_ms=-45.0, duration_ms=45.0, is_vowel=False, locked=True),
            Phoneme(symbol="ɪ", start_ms=0.0, duration_ms=20.0, is_vowel=True, locked=True),
            Phoneme(symbol="ŋ", start_ms=20.0, duration_ms=480.0, is_vowel=False, locked=True),
        ],
    )
    track.add_note(note)
    ensure_ordered_note_phonemes(track.notes, "en", lambda n: project.tick_duration_seconds(n.start_ticks, n.duration_ticks) * 1000.0)

    updated = editing.update_note(project, track.id, note.id, {"duration_ticks": 96})
    assert updated.duration_ticks == 96
    for prev, nxt in zip(updated.phonemes, updated.phonemes[1:], strict=False):
        assert abs((prev.start_ms + prev.duration_ms) - nxt.start_ms) <= 0.75
    editing.validate_project(project)


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_round11_draft_numeric_inputs_and_tracklist_clip_e2e(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path(os.environ.get("BDF_STUDIO_CHROME") or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    data = tmp_path / "data"
    store = ProjectStore(data / "projects")
    project = store.create("Round 11 E2E QA")
    audio_track = Track(name="Audio Input Track", type=TrackType.AUDIO)
    project.add_track(audio_track)
    for idx in range(5):
        project.add_track(Track(name=f"Extra {idx + 1}", type=TrackType.VOCAL))
    store.save(project)

    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(data)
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
    try:
        _wait_health(base)
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox"])
            try:
                context = browser.new_context(viewport={"width": 1360, "height": 880})
                page = context.new_page()
                page.add_init_script("localStorage.setItem('bdf_studio.locale', 'en')")
                page.goto(f"{base}/?round11-qa={time.time()}", wait_until="networkidle")
                page.wait_for_selector(".arrangement-view canvas", timeout=7000)

                # W11-09: .tracks-lane-clip uses marginTop rather than paddingTop so overflow clips at content box
                clip_styles = page.locator(".tracks-lane-clip").evaluate("""el => {
                    const style = getComputedStyle(el)
                    return { paddingTop: style.paddingTop, marginTop: parseFloat(style.marginTop || '0') }
                }""")
                assert clip_styles["paddingTop"] == "0px", clip_styles
                assert clip_styles["marginTop"] > 0, clip_styles

                # W11-06: Latency comp input accepts clearing + sequential typing without snapping to 0
                page.locator(".record-prefs-toggle").click()
                lat_input = page.get_by_label("Recording latency compensation milliseconds", exact=True)
                lat_input.click()
                lat_input.select_text()
                lat_input.press("Backspace")
                assert lat_input.input_value() == ""
                lat_input.press_sequentially("40", delay=15)
                lat_input.press("Enter")
                assert lat_input.input_value() == "40"
                page.get_by_label("Close recording preferences", exact=True).click()

                # W11-07: Mixer audio input channel preserves out-of-range typing and clamps to 64 on blur instead of resetting to Auto
                page.get_by_label("Toggle mixer", exact=True).click()
                page.wait_for_selector(".mixer-panel", timeout=4000)
                channel_input = page.get_by_label("Audio Input Track audio input channel", exact=True)
                channel_input.click()
                channel_input.press_sequentially("65", delay=15)
                assert channel_input.input_value() == "65"
                channel_input.press("Enter")
                assert channel_input.input_value() == "64"
                _wait_for(
                    lambda: httpx.get(f"{base}/api/projects/{project.id}", timeout=1).json().get("metadata", {}).get("audio_input_channels", {}).get(audio_track.id) == 64,
                    message="Mixer audio channel '65' did not clamp to 64 cleanly",
                )

                # W11-03: Karaoke Font size preserves clearing/typing and clamps to [36, 96] on commit
                page.locator(".bdf-dock-pill").click()
                page.wait_for_selector(".v2-drawer-tabs", timeout=4000)
                page.locator(".v2-drawer-tabs button", has_text="Export").click()
                page.wait_for_selector(".karaoke-style-editor", timeout=4000)
                font_input = page.locator(".karaoke-style-editor").get_by_label("Font size", exact=True)
                font_input.click()
                font_input.select_text()
                font_input.press("Backspace")
                assert font_input.input_value() == ""
                font_input.press_sequentially("200", delay=15)
                assert font_input.input_value() == "200"
                font_input.press("Enter")
                assert font_input.input_value() == "96"
                _wait_for(
                    lambda: httpx.get(f"{base}/api/projects/{project.id}", timeout=1).json().get("metadata", {}).get("karaoke_style", {}).get("font_size") == 96,
                    message="Karaoke font_size '200' did not clamp cleanly to 96",
                )
            finally:
                browser.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=5)
        except Exception:
            server.kill()
        stdout.close()
        stderr.close()
