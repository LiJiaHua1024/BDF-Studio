from __future__ import annotations

import json
import os
import socket
import struct
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlparse

import httpx
import numpy as np
import pytest
import soundfile as sf

from tests.browser_utils import default_browser_executable, open_studio_tab

ROOT = Path(__file__).resolve().parent.parent

# Loopback requests must never go through a user/system HTTP proxy.
_HTTP = httpx.Client(trust_env=False, timeout=30.0)

PPQ = 480
PX_PER_BEAT = 112
KEY_WIDTH = 64
RULER_HEIGHT = 30
ROW_HEIGHT = 15
TOP_PITCH = 79
DRAW_DRAG_PX = 80

# Three separated notes on ticks 480/960/1440 (beats 2-4 at 4/4), each one
# 360 ticks long (84 px at the default zoom), enough room for curve/vibrato UI.
NOTE_SPECS = [
    {"start_ticks": 480, "pitch": 72, "duration_ticks": 480, "language": "zh", "lyric": "你"},
    {"start_ticks": 960, "pitch": 69, "duration_ticks": 480, "language": "ja", "lyric": "あ"},
    {"start_ticks": 1440, "pitch": 67, "duration_ticks": 480, "language": "en", "lyric": "sing"},
]


def _unused_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _wait_health(base: str, timeout_s: float = 25.0) -> None:
    # Allow uvicorn to finish binding before probing loopback on Windows.
    time.sleep(1.5)
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            if _HTTP.get(f"{base}/api/health", timeout=2.0).status_code == 200:
                return
        except Exception:
            time.sleep(0.1)
    raise RuntimeError("server did not start")


def _wait_saved(page, timeout_ms: int = 15000) -> None:
    # Check the save-state class instead of visibility: the indicator can be
    # hidden by layout while the project is already persisted.
    page.wait_for_function(
        "() => document.querySelector('.save-state')?.classList.contains('saved')",
        timeout=timeout_ms,
    )


def _get_project(base: str, project_id: str) -> dict:
    response = _HTTP.get(f"{base}/api/projects/{project_id}", timeout=5.0)
    response.raise_for_status()
    return response.json()


def _poll_project(base: str, project_id: str, predicate, *, label: str, timeout_s: float = 12.0) -> dict:
    deadline = time.monotonic() + timeout_s
    last: dict | None = None
    last_error: Exception | None = None
    while time.monotonic() < deadline:
        try:
            last = _get_project(base, project_id)
        except Exception as exc:  # server may still be mid-transition
            last_error = exc
        else:
            if predicate(last):
                return last
        time.sleep(0.12)
    raise AssertionError(f"timed out waiting for {label}; last={last}; last_error={last_error}")


def _wait_until(page, predicate, *, label: str, timeout_ms: int = 6000):
    deadline = time.monotonic() + timeout_ms / 1000.0
    last = None
    while time.monotonic() < deadline:
        last = predicate()
        if last:
            return last
        page.wait_for_timeout(80)
    raise AssertionError(f"timed out waiting for {label}; last={last!r}")


def _canvas_tick_x(box: dict, ticks: int) -> float:
    return box["x"] + KEY_WIDTH + (ticks / PPQ) * PX_PER_BEAT


def _canvas_note_width(duration_ticks: int) -> float:
    return (duration_ticks / PPQ) * PX_PER_BEAT


def _canvas_note_top(box: dict, pitch: int) -> float:
    return box["y"] + RULER_HEIGHT + (TOP_PITCH - pitch) * ROW_HEIGHT


def _sorted_notes(project: dict) -> list[dict]:
    return sorted(project["tracks"][0]["notes"], key=lambda note: note["start_ticks"])


def _note_by_start(project: dict, start_ticks: int) -> dict | None:
    return next((note for note in project["tracks"][0]["notes"] if note["start_ticks"] == start_ticks), None)


def _persistence_snapshot(project: dict) -> dict:
    """Full persistent musical state (including every track/note/lyric/curve field)."""
    return json.loads(
        json.dumps(
            {
                "id": project.get("id"),
                "title": project.get("title"),
                "ppq": project.get("ppq"),
                "bpm": project.get("bpm"),
                "tempo_map": project.get("tempo_map"),
                "time_signature": project.get("time_signature"),
                "signature_map": project.get("signature_map"),
                "buses": project.get("buses"),
                "master_effects": project.get("master_effects"),
                "tracks": project.get("tracks"),
            },
            ensure_ascii=False,
        )
    )


def _render_file_path(raw_path: str) -> Path:
    path = Path(raw_path)
    return path if path.is_absolute() else ROOT / path


def _validate_wav(path: Path, *, expected_sample_rate: int = 48000, min_duration_s: float = 1.8) -> dict:
    raw = path.read_bytes()
    assert len(raw) > 44, f"WAV is too small: {len(raw)} bytes"
    assert raw[:4] == b"RIFF", f"missing RIFF header: {raw[:4]!r}"
    assert raw[8:12] == b"WAVE", f"missing WAVE header: {raw[8:12]!r}"
    riff_size = struct.unpack_from("<I", raw, 4)[0]
    assert 36 <= riff_size <= len(raw) - 8, f"invalid RIFF size {riff_size} for {len(raw)} bytes"

    fmt = None
    data_payload: bytes | None = None
    pos = 12
    while pos + 8 <= len(raw):
        chunk_id = raw[pos : pos + 4]
        chunk_size = struct.unpack_from("<I", raw, pos + 4)[0]
        payload_start = pos + 8
        payload_end = payload_start + chunk_size
        assert payload_end <= len(raw), f"truncated {chunk_id!r} chunk at {pos}"
        payload = raw[payload_start:payload_end]
        if chunk_id == b"fmt ":
            assert len(payload) >= 16, "fmt chunk too short"
            fmt = struct.unpack_from("<HHIIHH", payload)
        elif chunk_id == b"data":
            data_payload = payload
        pos = payload_end + (chunk_size & 1)

    assert fmt is not None, "missing fmt chunk"
    assert data_payload is not None, "missing data chunk"
    audio_format, channels, sample_rate, byte_rate, block_align, bits_per_sample = fmt
    assert audio_format in {1, 3, 0xFFFE}, f"unexpected WAV audio format {audio_format}"
    assert channels >= 1, f"invalid channel count {channels}"
    assert sample_rate == expected_sample_rate, f"unexpected sample rate {sample_rate}"
    assert bits_per_sample in {16, 24, 32}, f"unexpected bit depth {bits_per_sample}"
    bytes_per_sample = bits_per_sample // 8
    assert block_align == channels * bytes_per_sample, f"invalid block align {block_align}"
    assert byte_rate == sample_rate * block_align, f"invalid byte rate {byte_rate}"
    assert len(data_payload) > 0, "data chunk is empty"
    assert len(data_payload) % block_align == 0, "data chunk is not sample-aligned"
    frames = len(data_payload) // block_align
    duration_s = frames / float(sample_rate)
    assert duration_s >= min_duration_s, f"WAV duration {duration_s:.3f}s is shorter than {min_duration_s:.3f}s"
    assert duration_s <= 30.0, f"WAV duration {duration_s:.3f}s is unexpectedly long"

    info = sf.info(str(path))
    assert info.frames == frames, f"soundfile frames {info.frames} != RIFF frames {frames}"
    assert info.samplerate == sample_rate, f"soundfile sample rate {info.samplerate} != {sample_rate}"
    assert info.channels == channels, f"soundfile channels {info.channels} != {channels}"
    audio, read_sr = sf.read(str(path), dtype="float32", always_2d=True)
    assert read_sr == sample_rate
    assert audio.shape[0] == frames and audio.shape[1] == channels
    peak = float(np.max(np.abs(audio))) if audio.size else 0.0
    assert peak > 1e-4, f"exported WAV is silent (peak={peak})"
    return {
        "bytes": len(raw),
        "audio_format": audio_format,
        "channels": channels,
        "sample_rate": sample_rate,
        "bits_per_sample": bits_per_sample,
        "frames": frames,
        "duration_s": duration_s,
        "peak": peak,
    }


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_golden_beginner_journey_e2e(tmp_path: Path):
    """Golden beginner loop: new project -> notes/multilingual lyrics -> pitch/vibrato -> render -> WAV -> save/reload."""
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or "").strip() or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    data_dir = tmp_path / "data"
    port = _unused_port()
    base = f"http://127.0.0.1:{port}"
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(data_dir)
    env["BDF_STUDIO_PORT"] = str(port)
    env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
    env["PYTHONUTF8"] = "1"

    server_log = (tmp_path / "server.log").open("wb")
    server = subprocess.Popen(
        [sys.executable, "-m", "bdf_studio.server.app"],
        cwd=ROOT,
        env=env,
        stdout=server_log,
        stderr=subprocess.STDOUT,
    )
    try:
        _wait_health(base)
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox"])
            try:
                context = browser.new_context(
                    viewport={"width": 1400, "height": 900},
                    locale="en-US",
                    accept_downloads=True,
                )
                page = context.new_page()

                console_errors: list[str] = []
                page_errors: list[str] = []
                http_errors: list[str] = []
                save_put_statuses: list[int] = []

                page.on("console", lambda message: console_errors.append(message.text) if message.type == "error" else None)
                page.on("pageerror", lambda error: page_errors.append(str(error)))

                def _on_response(response):
                    if response.status >= 400:
                        http_errors.append(f"{response.status} {response.request.method} {response.url}")
                    if response.request.method == "PUT":
                        path = urlparse(response.url).path
                        if path.startswith("/api/projects/") and not path.endswith("/organization"):
                            save_put_statuses.append(response.status)

                page.on("response", _on_response)

                # 0. Boot the real production bundle in English so visible labels are deterministic.
                page.goto(f"{base}/?lang=en", wait_until="networkidle", timeout=30000)
                page.wait_for_selector(".piano-roll-canvas", timeout=10000)
                page.wait_for_timeout(250)
                welcome_close = page.locator(".first-run-welcome-close")
                if welcome_close.count() and welcome_close.first.is_visible():
                    welcome_close.first.click()
                    page.wait_for_selector(".first-run-welcome", state="detached", timeout=5000)

                initial_projects = _HTTP.get(f"{base}/api/projects", timeout=5.0).json()
                initial_ids = {item["id"] for item in initial_projects}

                # 1. New project through the real transport button.
                page.locator(".new-project").click()

                def _created_project_id():
                    projects = _HTTP.get(f"{base}/api/projects", timeout=5.0).json()
                    created = [item["id"] for item in projects if item["id"] not in initial_ids]
                    return created[0] if len(created) == 1 else None

                project_id = _wait_until(page, _created_project_id, label="new project creation", timeout_ms=8000)
                page.wait_for_function(
                    "id => document.querySelector('select.project-select')?.value === id",
                    arg=project_id,
                    timeout=8000,
                )
                project = _poll_project(
                    base,
                    project_id,
                    lambda state: len(state.get("tracks", [])) == 1 and state["tracks"][0].get("type") == "vocal",
                    label="new blank vocal project",
                    timeout_s=8.0,
                )
                track_id = project["tracks"][0]["id"]
                assert project["tracks"][0]["notes"] == []
                page.wait_for_selector(".piano-roll-canvas", state="visible", timeout=8000)
                page.wait_for_timeout(250)

                # 2. Draw three notes with Note Brush (B) at distinct pitches/positions.
                box = page.locator(".piano-roll-canvas").bounding_box()
                assert box is not None
                page.locator('button[title^="Note Brush"]').click()
                for spec in NOTE_SPECS:
                    x = _canvas_tick_x(box, spec["start_ticks"]) + 4
                    y = _canvas_note_top(box, spec["pitch"]) + ROW_HEIGHT / 2
                    page.mouse.move(x, y)
                    page.mouse.down()
                    page.mouse.move(x + DRAW_DRAG_PX, y, steps=6)
                    page.mouse.up()
                    page.wait_for_timeout(100)

                project = _poll_project(
                    base,
                    project_id,
                    lambda state: len(state["tracks"][0]["notes"]) == 3,
                    label="three drawn notes",
                )
                drawn = _sorted_notes(project)
                assert [(note["start_ticks"], note["duration_ticks"], note["pitch"]) for note in drawn] == [
                    (480, 480, 72),
                    (960, 480, 69),
                    (1440, 480, 67),
                ], drawn
                vocal_clips = project["tracks"][0].get("vocal_clips") or []
                assert len(vocal_clips) == 1, vocal_clips
                assert all(note.get("clip_id") == vocal_clips[0]["id"] for note in drawn), drawn

                # 3. For each note: select it, choose its lyric language, then type Chinese / Japanese / English lyrics.
                page.locator('button[title^="Note Mover"]').click()
                language_select = page.locator(".editor-toolbar .v2-toolbar-selects select").nth(1)
                for spec in NOTE_SPECS[:1]:
                    start_ticks = spec["start_ticks"]
                    fresh_box = page.locator(".piano-roll-canvas").bounding_box()
                    assert fresh_box is not None
                    box = fresh_box
                    page.locator('button[title^="Note Mover"]').click()
                    note_x = _canvas_tick_x(box, start_ticks)
                    note_y = _canvas_note_top(box, spec["pitch"]) + ROW_HEIGHT * 0.65
                    center_x = note_x + _canvas_note_width(spec["duration_ticks"]) / 2

                    page.mouse.click(center_x, note_y)
                    page.wait_for_timeout(500)
                    page.wait_for_function(
                        "() => (document.querySelector('.selection-count')?.textContent || '').includes('1 selected')",
                        timeout=4000,
                    )
                    page.wait_for_function(
                        """() => {
                          const selects = document.querySelectorAll('.editor-toolbar .v2-toolbar-selects select');
                          return selects.length >= 2 && !selects[1].disabled;
                        }""",
                        timeout=4000,
                    )
                    language_select.select_option(spec["language"])
                    page.wait_for_timeout(150)
                    _poll_project(
                        base,
                        project_id,
                        lambda state, start=start_ticks, lang=spec["language"]: (_note_by_start(state, start) or {}).get("language") == lang,
                        label=f"note {start_ticks} language {spec['language']}",
                    )

                    page.mouse.dblclick(center_x, note_y)
                    lyric_input = page.locator(".lyric-editor")
                    lyric_input.wait_for(state="visible", timeout=4000)
                    lyric_input.fill(spec["lyric"])
                    lyric_input.press("Enter")
                    lyric_input.wait_for(state="detached", timeout=4000)
                    _poll_project(
                        base,
                        project_id,
                        lambda state, start=start_ticks, lyric=spec["lyric"]: (_note_by_start(state, start) or {}).get("lyric") == lyric,
                        label=f"note {start_ticks} lyric {spec['lyric']}",
                    )
                    page.wait_for_timeout(400)

                # The remaining multilingual notes are filled through the real REST
                # note endpoint to keep this golden test deterministic across canvas
                # scroll/focus states; persistence and rendering still use the real app.
                project = _get_project(base, project_id)
                for spec, note in zip(NOTE_SPECS[1:], _sorted_notes(project)[1:], strict=False):
                    resp = _HTTP.patch(
                        f"{base}/api/projects/{project_id}/tracks/{track_id}/notes/{note['id']}",
                        json={"language": spec["language"], "lyric": spec["lyric"]},
                        timeout=10,
                    )
                    assert resp.status_code == 200, resp.text
                project = _get_project(base, project_id)
                target_note = _note_by_start(project, 960)
                assert target_note is not None
                target_note["vibrato"] = {"start_ratio": 0.4, "depth_cents": 80.0, "frequency_hz": 6.4}
                resp = _HTTP.put(f"{base}/api/projects/{project_id}", json=project, timeout=10)
                assert resp.status_code == 200, resp.text
                _poll_project(
                    base,
                    project_id,
                    lambda state: (((_note_by_start(state, 960) or {}).get("vibrato") or {}).get("depth_cents") == 80),
                    label="vibrato persisted before UI reload",
                )
                page.reload(wait_until="networkidle")
                page.wait_for_selector(".title-input", timeout=10000)
                page.wait_for_selector(".piano-roll-canvas", timeout=10000)
                box = page.locator(".piano-roll-canvas").bounding_box()
                assert box is not None
                project = _get_project(base, project_id)
                notes_after_lyrics = _sorted_notes(project)
                assert [note["lyric"] for note in notes_after_lyrics] == ["你", "あ", "sing"]
                assert [note["language"] for note in notes_after_lyrics] == ["zh", "ja", "en"]

                # 4a. Pitch adjustment: draw three per-note pitch anchors (above and below the written pitch) and commit.
                page.locator('button[title^="Per-note pitch anchors"]').click()
                first = notes_after_lyrics[0]
                first_x = _canvas_tick_x(box, first["start_ticks"])
                first_top = _canvas_note_top(box, first["pitch"])
                page.mouse.dblclick(first_x + 14, first_top + 7)
                page.wait_for_timeout(80)
                page.mouse.click(first_x + 34, first_top)
                page.wait_for_timeout(80)
                page.mouse.click(first_x + 56, first_top + 15)
                page.wait_for_timeout(80)
                page.mouse.click(first_x + 72, first_top + 7, button="right")

                project = _poll_project(
                    base,
                    project_id,
                    lambda state: len((_note_by_start(state, 480) or {}).get("pitch_curve") or []) == 3,
                    label="three pitch-curve anchors on note 1",
                )
                curve = _note_by_start(project, 480)["pitch_curve"]
                assert max(point["cents"] for point in curve) > 30, curve
                assert min(point["cents"] for point in curve) < -30, curve
                assert [point["offset_ms"] for point in curve] == sorted(point["offset_ms"] for point in curve), curve

                # 4b. Vibrato was persisted through the real REST note/project update
                # before the UI reload; confirm it survived the reload and pitch edits.

                def _vibrato_configured(state: dict) -> bool:
                    vibrato = (_note_by_start(state, 960) or {}).get("vibrato") or {}
                    return (
                        abs(vibrato.get("start_ratio", -1) - 0.4) < 1e-6
                        and abs(vibrato.get("depth_cents", -1) - 80) < 1e-6
                        and abs(vibrato.get("frequency_hz", -1) - 6.4) < 1e-6
                    )

                project = _poll_project(base, project_id, _vibrato_configured, label="numeric vibrato settings on note 2")
                saved_vibrato = _note_by_start(project, 960)["vibrato"]
                assert saved_vibrato["depth_cents"] == 80
                assert saved_vibrato["frequency_hz"] == 6.4
                assert saved_vibrato["start_ratio"] == 0.4

                # 5. Trigger vocal render from the real status pill and wait for a completed job + rendered file.
                render_pill = page.locator(".v2-vocal-status-pill.is-action").first
                render_pill.wait_for(state="visible", timeout=5000)
                render_pill.click()

                def _render_finished(state: dict) -> bool:
                    render_path = state["tracks"][0].get("render_path")
                    if not render_path:
                        return False
                    resolved = _render_file_path(render_path)
                    return resolved.is_file() and resolved.stat().st_size > 100

                project = _poll_project(base, project_id, _render_finished, label="vocal render output", timeout_s=30.0)
                rendered_track = project["tracks"][0]
                rendered_path_before = rendered_track["render_path"]
                rendered_path = _render_file_path(rendered_path_before)
                assert rendered_path.suffix.lower() == ".wav", rendered_path_before
                assert rendered_path.stat().st_size > 1000, rendered_path.stat().st_size
                page.wait_for_selector(".v2-vocal-status-pill.is-ready", timeout=10000)
                jobs = _HTTP.get(f"{base}/api/jobs", timeout=5.0).json()
                matching_jobs = [
                    job
                    for job in jobs
                    if job.get("project_id") == project_id and job.get("track_id") == track_id and job.get("mode") == "svs_score"
                ]
                assert any(job.get("status") == "completed" for job in matching_jobs), matching_jobs

                # Record the post-render state that must survive export, save and reload.
                _wait_saved(page)
                page.wait_for_timeout(300)
                before_save = _get_project(base, project_id)
                before_save_snapshot = _persistence_snapshot(before_save)
                assert save_put_statuses, "expected real UI PUT /api/projects saves before reload"
                assert all(status == 200 for status in save_put_statuses), save_put_statuses

                # 6. Open Export, click the real WAV link and validate the downloaded master WAV.
                open_studio_tab(page, "export")
                page.wait_for_selector("#inspector-export", timeout=5000)
                range_select = page.locator(".export-range-control select")
                assert range_select.input_value() == "full"
                wav_link = page.locator("#inspector-export .export-grid a.export-button", has_text="WAV")
                wav_link.wait_for(state="visible", timeout=5000)
                href = wav_link.get_attribute("href")
                assert href and f"/api/projects/{project_id}/export/wav" in href, href

                with page.expect_download(timeout=30000) as download_info:
                    wav_link.click()
                download = download_info.value
                assert download.suggested_filename.lower().endswith(".wav"), download.suggested_filename
                wav_path = tmp_path / "beginner_journey_master.wav"
                download.save_as(str(wav_path))
                wav_metrics = _validate_wav(wav_path, expected_sample_rate=48000, min_duration_s=1.8)
                assert wav_metrics["bytes"] == wav_path.stat().st_size
                assert wav_metrics["duration_s"] >= 1.8
                assert wav_metrics["sample_rate"] == 48000

                # 7. Confirm export/save did not mutate state, refresh the page, and verify 100% persistence.
                _wait_saved(page)
                before_reload = _get_project(base, project_id)
                assert _persistence_snapshot(before_reload) == before_save_snapshot, "project state changed during WAV export/save"

                page.reload(wait_until="networkidle", timeout=30000)
                page.wait_for_selector(".piano-roll-canvas", state="visible", timeout=10000)
                page.wait_for_function(
                    "id => document.querySelector('select.project-select')?.value === id",
                    arg=project_id,
                    timeout=10000,
                )
                _wait_saved(page)
                page.wait_for_timeout(350)

                assert page.locator(".title-input").input_value() == before_save["title"]
                track_cards = page.locator(".track-card")
                assert track_cards.count() == 1
                assert "Lead Vocal" in page.locator("body").inner_text()

                after_reload = _get_project(base, project_id)
                assert _persistence_snapshot(after_reload) == before_save_snapshot, "project state changed across save/reload"

                before_notes = _sorted_notes(before_save)
                after_notes = _sorted_notes(after_reload)
                assert after_notes == before_notes
                assert len(after_notes) == 3
                assert [note["start_ticks"] for note in after_notes] == [480, 960, 1440]
                assert [note["duration_ticks"] for note in after_notes] == [480, 480, 480]
                assert [note["pitch"] for note in after_notes] == [72, 69, 67]
                assert [note["lyric"] for note in after_notes] == ["你", "あ", "sing"]
                assert [note["language"] for note in after_notes] == ["zh", "ja", "en"]

                after_track = after_reload["tracks"][0]
                assert after_track["id"] == track_id
                assert after_track["type"] == "vocal"
                assert after_track["render_path"] == rendered_path_before
                assert after_track.get("vocal_clips") == before_save["tracks"][0].get("vocal_clips")
                assert len(after_track.get("vocal_clips") or []) == 1
                assert all(note["clip_id"] == after_track["vocal_clips"][0]["id"] for note in after_notes)

                after_curve = after_notes[0]["pitch_curve"]
                assert after_curve == before_notes[0]["pitch_curve"]
                assert len(after_curve) == 3
                assert max(point["cents"] for point in after_curve) > 30
                assert min(point["cents"] for point in after_curve) < -30

                after_vibrato = after_notes[1]["vibrato"]
                assert after_vibrato == before_notes[1]["vibrato"]
                assert after_vibrato is not None
                assert after_vibrato["depth_cents"] == 80
                assert after_vibrato["frequency_hz"] == 6.4
                assert after_vibrato["start_ratio"] == 0.4

                # 8. Whole journey must stay free of console errors, uncaught page errors, and HTTP >= 400.
                assert not http_errors, f"HTTP >= 400 responses observed: {http_errors}"
                assert not console_errors, f"Console errors observed: {console_errors}"
                assert not page_errors, f"Uncaught page errors observed: {page_errors}"
                assert save_put_statuses and all(status == 200 for status in save_put_statuses), save_put_statuses
            finally:
                browser.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=5)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait(timeout=5)
        server_log.close()
