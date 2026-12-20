from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
import zipfile
from pathlib import Path

import httpx
import numpy as np
import pytest
import soundfile as sf

import bdf_studio.core.editing as editing
from bdf_studio.core.audio_editing import process_audio_clip
from bdf_studio.core.consolidation import consolidate_project_clips
from bdf_studio.core.models import AudioClip, MidiClip, MidiNote, Project, Track, TrackType
from bdf_studio.core.project_store import ProjectStore
from bdf_studio.exporters.master import (
    _project_master_mix,
    _track_audio_buffers,
    _track_has_audible_source,
    export_stems_zip,
)
from bdf_studio.server.app import merge_unacknowledged_render_outputs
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


def _wait_for(predicate, timeout: float = 10.0, interval: float = 0.12, message: str = "condition timed out"):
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


def _write_tone(path: Path, freq: float = 440.0, seconds: float = 1.0, sr: int = 24000, ramp: bool = False) -> None:
    t = np.arange(int(seconds * sr), dtype=np.float32) / float(sr)
    wave = 0.3 * np.sin(2.0 * np.pi * freq * t)
    if ramp:
        # Asymmetric envelope (quiet first half, loud second half) so reversing cleanly changes half-energies
        env = np.linspace(0.05, 1.0, len(t), dtype=np.float32) ** 2
        wave = wave * env
    stereo = np.stack([wave, wave], axis=1).astype(np.float32)
    sf.write(path, stereo, sr, subtype="PCM_24")


def test_audio_and_accompaniment_render_path_never_leaks_ghost_audio(tmp_path):
    sr = 24000
    ai_wav = tmp_path / "ai_generated.wav"
    _write_tone(ai_wav, freq=440.0, seconds=1.0, sr=sr, ramp=True)

    # 1) Legacy stale render_path directly in master exporter must not count as audible on media tracks
    stale_proj = Project(title="Stale Media Render Path", bpm=120.0)
    stale_acc = stale_proj.add_track(Track(name="Stale BGM", type=TrackType.ACCOMPANIMENT, render_path=str(ai_wav)))
    assert _track_has_audible_source(stale_proj, stale_acc) is False
    assert _track_audio_buffers(stale_proj, stale_acc, sr) == []

    # 2) Deleting the AudioClip clears track.render_path and leaves master/stems silent
    del_proj = Project(title="Delete Clip Render Path", bpm=120.0)
    del_track = del_proj.add_track(Track(name="SVC Out", type=TrackType.AUDIO, render_path=str(ai_wav)))
    del_clip = AudioClip(path=str(ai_wav), start_ticks=0, duration_ticks=960)
    del_track.clips.append(del_clip)
    assert editing.delete_audio_clip(del_proj, del_track.id, del_clip.id) is True
    assert del_track.render_path is None
    assert _track_has_audible_source(del_proj, del_track) is False
    assert _track_audio_buffers(del_proj, del_track, sr) == []
    deleted_mix = _project_master_mix(del_proj, sr)
    assert deleted_mix.size == 0 or float(np.max(np.abs(deleted_mix))) == 0.0

    # 3) Processing clip (reverse) clears track.render_path so unedited render_path is not mixed underneath
    proc_proj = Project(title="Process Clip Render Path", bpm=120.0)
    proc_track = proc_proj.add_track(Track(name="Separated Vocal", type=TrackType.AUDIO, render_path=str(ai_wav), volume=1.0))
    proc_clip = AudioClip(path=str(ai_wav), start_ticks=0, duration_ticks=960)
    proc_track.clips.append(proc_clip)
    process_audio_clip(proc_proj, proc_clip, "reverse", tmp_path / "uploads")
    assert proc_track.render_path is None
    assert proc_clip.path != str(ai_wav)

    mixed = _project_master_mix(proc_proj, sr)
    first_quarter_rms = float(np.sqrt(np.mean(mixed[: sr // 4] ** 2)))
    last_quarter_rms = float(np.sqrt(np.mean(mixed[3 * sr // 4 : sr] ** 2)))
    # Original was loud at the end and quiet at the start; reversed must be loud at start, quiet at end (no unreversed ghost!)
    assert first_quarter_rms > last_quarter_rms * 4.0

    stems_zip = tmp_path / "stems.zip"
    export_stems_zip(proc_proj, stems_zip, sample_rate=sr)
    with zipfile.ZipFile(stems_zip) as archive:
        wav_names = [name for name in archive.namelist() if name.endswith(".wav")]
        assert len(wav_names) == 1
        archive.extract(wav_names[0], tmp_path / "extracted")
        stem_data, _ = sf.read(tmp_path / "extracted" / wav_names[0], always_2d=True)
        stem_first = float(np.sqrt(np.mean(stem_data[: sr // 4] ** 2)))
        stem_last = float(np.sqrt(np.mean(stem_data[3 * sr // 4 : sr] ** 2)))
        assert stem_first > stem_last * 4.0

    # 4) Consolidating clip clears track.render_path so pre-consolidation audio is not doubled
    cons_proj = Project(title="Consolidate Render Path", bpm=120.0)
    cons_track = cons_proj.add_track(Track(name="Flash BGM", type=TrackType.ACCOMPANIMENT, render_path=str(ai_wav)))
    cons_clip = AudioClip(path=str(ai_wav), start_ticks=0, duration_ticks=960)
    cons_track.clips.append(cons_clip)
    consolidate_project_clips(cons_proj, [cons_clip.id], tmp_path / "cons", sample_rate=sr)
    assert cons_track.render_path is None
    assert len(cons_track.clips) == 1
    assert cons_track.clips[0].path != str(ai_wav)
    assert len(_track_audio_buffers(cons_proj, cons_track, sr)) == 1

    # 5) merge_unacknowledged_render_outputs must NOT resurrect render_path when client deleted the clip on AUDIO/ACCOMPANIMENT,
    #    while still preserving render_path on VOCAL tracks
    current = Project(title="PUT Merge Check", updated_at=100.0)
    curr_audio = current.add_track(Track(name="SVC", type=TrackType.AUDIO, render_path=str(ai_wav), render_revision=1))
    curr_audio.clips.append(AudioClip(path=str(ai_wav), start_ticks=0, duration_ticks=960))
    vocal_wav = tmp_path / "vocal.wav"
    _write_tone(vocal_wav, freq=330.0, seconds=0.5, sr=sr)
    curr_vocal = current.add_track(Track(name="Lead", type=TrackType.VOCAL, render_path=str(vocal_wav), render_revision=2))

    incoming = current.model_copy(deep=True)
    incoming.updated_at = 200.0
    incoming.track(curr_audio.id).clips = []
    incoming.track(curr_audio.id).render_path = None
    incoming.track(curr_vocal.id).render_path = None

    merged = merge_unacknowledged_render_outputs(current, incoming)
    assert merged.track(curr_audio.id).render_path is None
    assert merged.track(curr_vocal.id).render_path == str(vocal_wav)


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_round12_draft_escape_gm_playhead_clip_and_frozen_audio_editor_e2e(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path(os.environ.get("BDF_STUDIO_CHROME") or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    data = tmp_path / "data"
    store = ProjectStore(data / "projects")
    project = Project(title="Round 12 E2E QA", bpm=120.0, ppq=480)
    keys = project.add_track(Track(name="Keys", type=TrackType.MIDI, volume=0.8))
    keys.midi_clips.append(
        MidiClip(
            start_ticks=0,
            duration_ticks=1920,
            notes=[MidiNote(start_ticks=0, duration_ticks=480, pitch=60, velocity=100)],
        )
    )
    store.save(project)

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
    try:
        _wait_health(base)
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox"])
            try:
                context = browser.new_context(viewport={"width": 1400, "height": 900})
                page = context.new_page()
                page.add_init_script("localStorage.setItem('bdf_studio.locale', 'en')")
                page.goto(f"{base}/?round12-qa={time.time()}", wait_until="networkidle")
                page.wait_for_selector(".general-midi-editor .general-midi-canvas-wrap canvas", timeout=7000)

                # W12-04: GeneralMidiEditor hides playhead overlay when scrolled right past playheadTicks=0
                gm_canvas = page.locator(".general-midi-canvas-wrap canvas")
                gm_box = gm_canvas.bounding_box()
                assert gm_box
                page.mouse.move(gm_box["x"] + 220, gm_box["y"] + 80)
                page.mouse.wheel(320, 0)
                page.wait_for_timeout(160)
                hidden_state = page.locator(".general-midi-playhead-overlay").evaluate("""el => ({
                    display: getComputedStyle(el).display,
                    transform: el.style.transform
                })""")
                assert hidden_state["display"] == "none", hidden_state

                # W12-03: DraftNumberInput discards cancelled draft on Escape instead of committing via synchronous blur
                page.locator(".record-prefs-toggle").click()
                lat_input = page.get_by_label("Recording latency compensation milliseconds", exact=True)
                lat_input.click()
                lat_input.select_text()
                lat_input.press("Backspace")
                lat_input.press_sequentially("40", delay=15)
                lat_input.press("Enter")
                assert lat_input.input_value() == "40"
                assert page.evaluate("() => localStorage.getItem('bdf_studio_record_latency_comp_ms')") == "40"
                lat_input.click()
                lat_input.select_text()
                lat_input.press("Backspace")
                assert lat_input.input_value() == ""
                lat_input.press("Escape")
                assert lat_input.input_value() == "40"
                assert page.evaluate("() => localStorage.getItem('bdf_studio_record_latency_comp_ms')") == "40"
                page.get_by_label("Close recording preferences", exact=True).click()

                page.locator(".bdf-dock-pill").click()
                page.wait_for_selector(".v2-drawer-tabs", timeout=4000)
                page.locator(".v2-drawer-tabs button", has_text="Export").click()
                page.wait_for_selector(".karaoke-style-editor", timeout=4000)
                font_input = page.locator(".karaoke-style-editor").get_by_label("Font size", exact=True)
                original_font = font_input.input_value()
                font_input.click()
                font_input.select_text()
                font_input.press_sequentially("4", delay=15)
                assert font_input.input_value() == "4"
                font_input.press("Escape")
                assert font_input.input_value() == original_font
                page.wait_for_timeout(320)
                assert httpx.get(f"{base}/api/projects/{project.id}", timeout=1).json().get("metadata", {}).get("karaoke_style", {}).get("font_size") in (None, int(original_font))
                font_input.click()
                font_input.select_text()
                font_input.press("Backspace")
                font_input.press_sequentially("200", delay=15)
                font_input.press("Enter")
                assert font_input.input_value() == "96"
                _wait_for(
                    lambda: httpx.get(f"{base}/api/projects/{project.id}", timeout=1).json().get("metadata", {}).get("karaoke_style", {}).get("font_size") == 96,
                    message="karaoke font_size did not clamp cleanly to 96",
                )
                page.get_by_label("Close studio drawer", exact=True).click()

                # W12-06: Opening Audio Clip Editor on a frozen track's cached audio clip stays open
                page.locator(".track-menu-button").first.click()
                page.wait_for_selector(".track-context-menu", timeout=3000)
                page.get_by_role("button", name="Freeze track", exact=True).click()
                _wait_for(
                    lambda: bool(httpx.get(f"{base}/api/projects/{project.id}", timeout=1).json()["tracks"][0].get("frozen")),
                    timeout=12.0,
                    message="track did not freeze",
                )
                page.wait_for_selector(".freeze-badge", timeout=4000)
                arrangement = page.locator(".arrangement-view canvas").bounding_box()
                assert arrangement
                page.mouse.dblclick(arrangement["x"] + 150, arrangement["y"] + 48)
                page.wait_for_selector(".audio-clip-editor", timeout=4000)
                page.wait_for_timeout(350)
                assert page.locator(".audio-clip-editor").is_visible(), "Frozen audio clip editor closed unexpectedly"
                page.locator(".audio-clip-editor").get_by_label("Close", exact=True).click()
                page.wait_for_selector(".audio-clip-editor", state="detached", timeout=3000)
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
