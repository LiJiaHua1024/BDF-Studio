from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
import wave
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from bdf_studio.core.freeze import freeze_context_hash, freeze_source_hash
from bdf_studio.core.midi_clips import create_midi_track
from bdf_studio.core.models import (
    AudioClip,
    EnvelopePoint,
    FrozenTrackState,
    MidiClip,
    MidiNote,
    Note,
    Project,
    Track,
    TrackType,
    VocalClip,
)
from bdf_studio.core.partial_clips import (
    move_arrangement_time_range_vertical,
    move_vocal_note_ranges_vertical,
)
from bdf_studio.core.project_store import ProjectStore
from bdf_studio.importers.ufdata import import_ufdata
from bdf_studio.server import app as server_app
from tests.browser_utils import default_browser_executable

ROOT = Path(__file__).resolve().parent.parent
LABEL_WIDTH = 0  # the arrangement canvas has no label gutter; the track rail is a separate element
AUTO_KEY_WIDTH = 64
GM_KEY_WIDTH = 58
RULER_HEIGHT = 24
ROW_HEIGHT = 62
PX_PER_BEAT = 112
PPQ = 480


def _write_tiny_wav(path: Path, duration_samples: int = 24000, sample_rate: int = 48000) -> Path:
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(b"\x00\x00" * duration_samples)
    return path


def _freeze_track(project: Project, track: Track, wav_path: Path) -> str:
    freeze_clip = AudioClip(
        id=f"frozen_{track.id}",
        path=str(wav_path),
        start_ticks=0,
        duration_ticks=1920,
    )
    track.clips.append(freeze_clip)
    track.frozen = FrozenTrackState(
        audio_path=str(wav_path),
        audio_clip_id=freeze_clip.id,
        sample_rate=48000,
        duration_ticks=1920,
        source_hash=freeze_source_hash(track),
        context_hash=freeze_context_hash(project),
    )
    return freeze_clip.id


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


def test_ufdata_preserves_default_bar_zero_signature_when_omitted(tmp_path):
    uf_path = tmp_path / "omitted_bar0.ufdata"
    payload = {
        "formatVersion": 1,
        "project": {
            "name": "Missing Bar Zero Sig",
            "tempos": [{"tickPosition": 0, "bpm": 120}],
            "timeSignatures": [{"measurePosition": 2, "numerator": 3, "denominator": 4}],
            "tracks": [
                {
                    "name": "Lead",
                    "notes": [{"key": 60, "tickOn": 0, "tickOff": 480, "lyric": "la"}],
                }
            ],
        },
    }
    uf_path.write_text(json.dumps(payload), encoding="utf-8")

    project = import_ufdata(uf_path)
    assert (project.time_signature.numerator, project.time_signature.denominator) == (4, 4)
    assert [(pt.bar, pt.numerator, pt.denominator) for pt in project.signature_map] == [(2, 3, 4)]


def test_diffsinger_import_corrupt_zip_returns_422_not_500(tmp_path, monkeypatch):
    bad_zip = tmp_path / "corrupt.zip"
    bad_zip.write_bytes(b"definitely not a valid zip archive")
    monkeypatch.setattr(server_app.render_service.diffsinger_library, "voicebanks_dir", tmp_path / "vb")
    monkeypatch.setattr(server_app.render_service.diffsinger_library, "vocoders_dir", tmp_path / "voc")

    with TestClient(server_app.app, raise_server_exceptions=False) as client:
        path_resp = client.post("/api/diffsinger/import", json={"path": str(bad_zip), "kind": "voicebank"})
        assert path_resp.status_code == 422

        with bad_zip.open("rb") as fh:
            upload_resp = client.post(
                "/api/diffsinger/import-archive",
                files={"file": ("corrupt.ouvb", fh, "application/zip")},
                data={"kind": "voicebank"},
            )
        assert upload_resp.status_code == 422


def test_vertical_range_move_skips_frozen_tracks_and_rejects_frozen_sources(tmp_path):
    wav = _write_tiny_wav(tmp_path / "frozen.wav")
    project = Project(title="Frozen Lane Parity", ppq=PPQ)
    v1 = Track(name="Vocal 1", type=TrackType.VOCAL, language="en")
    v1.notes.append(Note(start_ticks=0, duration_ticks=480, pitch=67, lyric="la"))
    v2 = Track(name="Vocal 2 (Frozen)", type=TrackType.VOCAL, language="en")
    v3 = Track(name="Vocal 3", type=TrackType.VOCAL, language="en")
    a1 = Track(name="Audio 1", type=TrackType.AUDIO)
    a1.clips.append(AudioClip(path=str(wav), start_ticks=0, duration_ticks=480))
    a2 = Track(name="Audio 2 (Frozen)", type=TrackType.AUDIO)
    a3 = Track(name="Audio 3", type=TrackType.AUDIO)
    project.tracks.extend([v1, v2, v3, a1, a2, a3])
    _freeze_track(project, v2, wav)
    a2_freeze_clip_id = _freeze_track(project, a2, wav)

    vocal_result = move_vocal_note_ranges_vertical(project, [v1.id], 0, 480, 0, track_delta=1)
    assert vocal_result["tracks"][0]["target_track_id"] == v3.id
    assert len(v1.notes) == 0
    assert len(v2.notes) == 0
    assert len(v3.notes) == 1

    with pytest.raises(ValueError, match="frozen"):
        move_vocal_note_ranges_vertical(project, [v2.id], 0, 480, 0, track_delta=1)

    mixed_result = move_arrangement_time_range_vertical(project, [a1.id], [v3.id], 0, 480, 0, track_delta=1)
    assert mixed_result["media_tracks"][0]["target_track_id"] == a3.id
    assert len(a1.clips) == 0
    assert [c.id for c in a2.clips] == [a2_freeze_clip_id]
    assert len(a3.clips) == 1

    with pytest.raises(ValueError, match="frozen"):
        move_arrangement_time_range_vertical(project, [a2.id], [], 0, 480, 0, track_delta=-1)


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_round15_browser_editors_and_frozen_range_e2e(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or "") or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    data = tmp_path / "data"
    wav = _write_tiny_wav(tmp_path / "frozen_vocal.wav")
    project = Project(title="Round 15 QA", ppq=PPQ)

    v1 = Track(name="Vocal 1", type=TrackType.VOCAL, voice_id="zero-shot-reference", language="en")
    clip1 = VocalClip(id="vc_r15_1", name="Vocal Clip 1", start_ticks=0, duration_ticks=960)
    clip1.automation.dynamic = [
        EnvelopePoint(ticks=240, value=0.75),
        EnvelopePoint(ticks=600, value=0.55),
    ]
    v1.vocal_clips = [clip1]
    note1 = Note(id="note_r15_1", clip_id=clip1.id, start_ticks=120, duration_ticks=480, pitch=69, lyric="la")
    v1.notes = [note1]

    v2 = Track(name="Vocal 2", type=TrackType.VOCAL, voice_id="zero-shot-reference", language="en")
    v3 = Track(name="Vocal 3", type=TrackType.VOCAL, voice_id="zero-shot-reference", language="en")

    midi_track = create_midi_track(project, "Keys")
    midi_clip = MidiClip(id="mc_r15_1", name="Keys Riff", start_ticks=0, duration_ticks=960)
    midi_clip.notes = [MidiNote(start_ticks=0, duration_ticks=480, pitch=60, velocity=100)]
    midi_track.midi_clips = [midi_clip]

    project.tracks = [v1, v2, v3, midi_track]
    _freeze_track(project, v2, wav)
    ProjectStore(data / "projects").save(project)

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]

    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(data)
    env["BDF_STUDIO_PORT"] = str(port)
    server = subprocess.Popen(
        [sys.executable, "-m", "bdf_studio.server.app"],
        cwd=ROOT,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    base = f"http://127.0.0.1:{port}"
    errors: list[str] = []
    try:
        _wait_health(base)
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox"])
            try:
                ctx = browser.new_context(viewport={"width": 1360, "height": 900})
                page = ctx.new_page()
                page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
                page.add_init_script(
                    f"localStorage.setItem('bdf_studio_ui_locale', 'en'); localStorage.setItem('bdf_studio_current_project_id', '{project.id}');"
                )
                page.goto(f"{base}/?round15-qa=1", wait_until="networkidle")
                page.wait_for_selector(".arrangement-view canvas", timeout=8000)

                # 1) W15-D2-04: AutomationLane Delete key removes automation range without deleting PianoRoll note.
                page.wait_for_selector(".piano-roll-canvas", timeout=6000)
                roll_box = page.locator(".piano-roll-canvas").bounding_box()
                assert roll_box is not None
                page.mouse.move(roll_box["x"] + AUTO_KEY_WIDTH + 60, roll_box["y"] + 80)
                page.keyboard.press("Control+a")
                page.wait_for_timeout(120)

                auto_canvas = page.locator(".automation-canvas-wrap canvas")
                auto_box = auto_canvas.bounding_box()
                assert auto_box is not None
                x_sel_start = auto_box["x"] + AUTO_KEY_WIDTH + (120 / PPQ) * PX_PER_BEAT
                x_sel_end = auto_box["x"] + AUTO_KEY_WIDTH + (420 / PPQ) * PX_PER_BEAT
                y_auto = auto_box["y"] + auto_box["height"] * 0.5
                page.mouse.move(x_sel_start, y_auto)
                page.keyboard.down("Shift")
                page.mouse.down()
                page.mouse.move(x_sel_end, y_auto, steps=6)
                page.mouse.up()
                page.keyboard.up("Shift")
                page.wait_for_selector(".automation-panel .v2-sel-ticks", timeout=3000)
                page.mouse.move(x_sel_end - 8, y_auto)
                page.keyboard.press("Delete")

                after_auto_delete = _wait_for(
                    lambda: (
                        item
                        if len((item := httpx.get(f"{base}/api/projects/{project.id}", timeout=1).json())["tracks"][0]["vocal_clips"][0]["automation"]["dynamic"]) == 1
                        else None
                    ),
                    message="AutomationLane Delete shortcut did not remove selected automation point",
                )
                assert len(after_auto_delete["tracks"][0]["notes"]) == 1, "PianoRoll note must remain intact when deleting AutomationLane range"
                assert after_auto_delete["tracks"][0]["vocal_clips"][0]["automation"]["dynamic"][0]["ticks"] == 600

                # 2) W15-D3-01: Collapse clip editor so all 4 arrangement rows are visible, then drag vocal range across frozen Vocal 2 onto Vocal 3.
                page.keyboard.press("Shift+Tab")
                page.wait_for_timeout(150)
                arr_box = page.locator(".arrangement-view canvas").bounding_box()
                assert arr_box is not None
                page.mouse.move(arr_box["x"] + LABEL_WIDTH + 18, arr_box["y"] + RULER_HEIGHT + 24)
                page.mouse.down()
                page.mouse.move(arr_box["x"] + LABEL_WIDTH + 180, arr_box["y"] + RULER_HEIGHT + 52, steps=6)
                page.mouse.up()
                page.wait_for_timeout(150)

                drag_x = arr_box["x"] + LABEL_WIDTH + 90
                drag_y = arr_box["y"] + RULER_HEIGHT + 9
                page.mouse.move(drag_x, drag_y)
                page.mouse.down()
                page.mouse.move(drag_x, drag_y + 2 * ROW_HEIGHT, steps=8)
                page.mouse.up()

                after_vertical = _wait_for(
                    lambda: (
                        item
                        if len((item := httpx.get(f"{base}/api/projects/{project.id}", timeout=1).json())["tracks"][2]["notes"]) == 1
                        else None
                    ),
                    message="Vertical vocal range move across frozen lane did not land on Vocal 3",
                )
                assert len(after_vertical["tracks"][0]["notes"]) == 0
                assert len(after_vertical["tracks"][1]["notes"]) == 0
                assert after_vertical["tracks"][1]["frozen"] is not None

                # 3) W15-D2-02: GeneralMidiEditor Erase double-click in CC lane must NOT create points; Mover double-click creates one.
                arr_box = page.locator(".arrangement-view canvas").bounding_box()
                assert arr_box is not None
                midi_row_y = arr_box["y"] + RULER_HEIGHT + 3 * ROW_HEIGHT + 10
                page.mouse.dblclick(arr_box["x"] + LABEL_WIDTH + 90, midi_row_y)
                page.wait_for_selector(".general-midi-editor", timeout=6000)
                page.locator('select[aria-label="MIDI controller lane"]').select_option("pitch_bend")
                page.locator(".general-midi-toolbar button[title*='Erase']").click()
                gm_box = page.locator(".general-midi-canvas-wrap canvas").bounding_box()
                assert gm_box is not None
                cc_y = gm_box["y"] + gm_box["height"] - 32
                page.mouse.dblclick(gm_box["x"] + GM_KEY_WIDTH + 140, cc_y)
                page.wait_for_timeout(450)
                state_after_erase = httpx.get(f"{base}/api/projects/{project.id}", timeout=1).json()
                gm_clip = next(t for t in state_after_erase["tracks"] if t["id"] == midi_track.id)["midi_clips"][0]
                assert len((gm_clip.get("controller_curves") or {}).get("pitch_bend", [])) == 0

                page.get_by_role("button", name="Mover", exact=True).click()
                page.mouse.dblclick(gm_box["x"] + GM_KEY_WIDTH + 140, cc_y)

                def _check_pb():
                    item = httpx.get(f"{base}/api/projects/{project.id}", timeout=1).json()
                    track_state = next(t for t in item["tracks"] if t["id"] == midi_track.id)
                    curves = track_state["midi_clips"][0].get("controller_curves") or {}
                    return item if len(curves.get("pitch_bend", [])) == 1 else None

                _wait_for(
                    _check_pb,
                    message="Mover double-click in CC lane did not create pitch_bend point",
                )
                assert not errors, f"Browser console errors recorded: {errors}"
            finally:
                browser.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=5)
        except Exception:
            server.kill()
