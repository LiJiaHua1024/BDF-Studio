from __future__ import annotations

import os
import socket
import struct
import subprocess
import sys
import time
import wave
import zipfile
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from bdf_studio.core.freeze import freeze_context_hash, freeze_source_hash
from bdf_studio.core.models import (
    AudioClip,
    FrozenTrackState,
    Note,
    Project,
    Track,
    TrackType,
    VocalClip,
)
from bdf_studio.core.partial_clips import move_clip_time_range
from bdf_studio.core.project_store import ProjectStore
from bdf_studio.core.templates import LocalTemplateLibrary
from bdf_studio.server import app as server_app
from tests.browser_utils import default_browser_executable

ROOT = Path(__file__).resolve().parent.parent
LABEL_WIDTH = 64
RULER_HEIGHT = 24
ROW_HEIGHT = 62
PX_PER_BEAT = 112
PPQ = 480


def _write_tiny_wav(path: Path, duration_samples: int = 96000, sample_rate: int = 48000) -> Path:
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


def _make_corrupt_deflate_zip(path: Path, entry_name: str, payload: bytes) -> Path:
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(entry_name, payload)
        info = zf.getinfo(entry_name)
        header_offset = info.header_offset

    raw = bytearray(path.read_bytes())
    name_len, extra_len = struct.unpack_from("<HH", raw, header_offset + 26)
    data_offset = header_offset + 30 + name_len + extra_len
    assert data_offset < len(raw)
    # Set RFC 1951 deflate block type to reserved 0b11 so zlib raises zlib.error deterministically.
    raw[data_offset] = (raw[data_offset] & ~0x07) | 0x06
    path.write_bytes(bytes(raw))
    return path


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


def test_clip_range_edits_skip_frozen_tracks_and_reject_explicit_frozen_source(tmp_path, monkeypatch):
    data = tmp_path / "data"
    wav = _write_tiny_wav(tmp_path / "clip.wav")
    store = ProjectStore(data / "projects")
    project = Project(title="Frozen Clip Range Guard", ppq=PPQ)
    frozen_vocal = Track(name="Frozen Vocal", type=TrackType.VOCAL, language="en")
    audio_track = Track(name="Audio", type=TrackType.AUDIO)
    audio_track.clips.append(AudioClip(path=str(wav), start_ticks=0, duration_ticks=1920))
    project.tracks.extend([frozen_vocal, audio_track])
    freeze_clip_id = _freeze_track(project, frozen_vocal, wav)
    store.save(project)

    monkeypatch.setattr(server_app, "store", store)
    monkeypatch.setattr(server_app, "publish_project", lambda *_args, **_kwargs: None)

    with pytest.raises(ValueError, match="frozen"):
        move_clip_time_range(project, 0, 960, 240, track_ids=[frozen_vocal.id])

    with TestClient(server_app.app, raise_server_exceptions=False) as client:
        split_resp = client.post(
            f"/api/projects/{project.id}/clips/range/split",
            json={"start_ticks": 480, "end_ticks": 960},
        )
        assert split_resp.status_code == 200, split_resp.text
        split_audio = next(t for t in split_resp.json()["project"]["tracks"] if t["id"] == audio_track.id)["clips"]
        assert [(c["start_ticks"], c["duration_ticks"]) for c in split_audio] == [(0, 480), (480, 480), (960, 960)]

        dis_resp = client.post(
            f"/api/projects/{project.id}/clips/range/disabled",
            json={"start_ticks": 480, "end_ticks": 960, "disabled": True},
        )
        assert dis_resp.status_code == 200, dis_resp.text
        dis_audio = next(t for t in dis_resp.json()["project"]["tracks"] if t["id"] == audio_track.id)["clips"]
        assert [c["disabled"] for c in dis_audio] == [False, True, False]

        move_resp = client.post(
            f"/api/projects/{project.id}/clips/range/move",
            json={"start_ticks": 480, "end_ticks": 960, "delta_ticks": 240},
        )
        assert move_resp.status_code == 200, move_resp.text

        del_resp = client.post(
            f"/api/projects/{project.id}/clips/range/delete",
            json={"start_ticks": 0, "end_ticks": 480},
        )
        assert del_resp.status_code == 200, del_resp.text
        final_frozen = next(t for t in del_resp.json()["project"]["tracks"] if t["id"] == frozen_vocal.id)
        assert [(c["id"], c["start_ticks"], c["duration_ticks"], c["disabled"]) for c in final_frozen["clips"]] == [
            (freeze_clip_id, 0, 1920, False)
        ]


def test_corrupt_deflate_zips_return_422_on_template_mxl_and_ustx(tmp_path, monkeypatch):
    tpl_zip = _make_corrupt_deflate_zip(tmp_path / "corrupt.bdf-template.zip", "template.json", b'{"id":"tpl"}' * 20)
    mxl_zip = _make_corrupt_deflate_zip(tmp_path / "corrupt.mxl", "score.musicxml", b"<score-partwise>" * 20)
    ustx_zip = _make_corrupt_deflate_zip(tmp_path / "corrupt.zip", "song.ustx", b"name: test\n" * 20)

    tpl_lib = LocalTemplateLibrary(tmp_path / "templates", tmp_path / "instances")
    monkeypatch.setattr(server_app, "template_library", tpl_lib)
    monkeypatch.setattr(server_app, "UPLOADS", tmp_path / "uploads")

    with TestClient(server_app.app, raise_server_exceptions=False) as client:
        with tpl_zip.open("rb") as fh:
            r_tpl = client.post(
                "/api/templates/import",
                files={"file": ("corrupt.bdf-template.zip", fh, "application/zip")},
            )
        assert r_tpl.status_code == 422

        with mxl_zip.open("rb") as fh:
            r_mxl = client.post(
                "/api/import/musicxml",
                files={"file": ("corrupt.mxl", fh, "application/vnd.recordare.musicxml")},
            )
        assert r_mxl.status_code == 422

        with ustx_zip.open("rb") as fh:
            r_ustx = client.post(
                "/api/import/ustx",
                files={"file": ("corrupt.zip", fh, "application/zip")},
            )
        assert r_ustx.status_code == 422


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_round16_browser_shortcuts_and_audio_slip_e2e(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or "") or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    data = tmp_path / "data"
    wav = _write_tiny_wav(tmp_path / "audio_slip.wav")
    project = Project(title="Round 16 QA", ppq=PPQ)

    vocal_track = Track(name="Vocal 1", type=TrackType.VOCAL, voice_id="zero-shot-reference", language="en")
    vocal_clip = VocalClip(id="vc_r16_1", name="Vocal Clip 1", start_ticks=0, duration_ticks=960)
    vocal_track.vocal_clips = [vocal_clip]
    vocal_track.notes = [Note(id="n_r16_1", clip_id=vocal_clip.id, start_ticks=120, duration_ticks=480, pitch=67, lyric="la")]

    audio_track = Track(name="Audio 1", type=TrackType.AUDIO)
    audio_track.clips = [AudioClip(id="ac_r16_1", path=str(wav), start_ticks=0, duration_ticks=1440, offset_ticks=480)]

    project.tracks = [vocal_track, audio_track]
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
                ctx = browser.new_context(viewport={"width": 1360, "height": 880})
                page = ctx.new_page()
                page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
                page.add_init_script(
                    f"localStorage.setItem('bdf_studio_ui_locale', 'en'); localStorage.setItem('bdf_studio_current_project_id', '{project.id}');"
                )
                page.goto(f"{base}/?round16-qa=1", wait_until="networkidle")
                page.wait_for_selector(".arrangement-view canvas", timeout=8000)

                arr_box = page.locator(".arrangement-view canvas").bounding_box()
                assert arr_box is not None

                # W16-D3-01: Select VocalClip header, press 0 to disable, then Delete to remove.
                vc_x = arr_box["x"] + LABEL_WIDTH + 90
                vc_y = arr_box["y"] + RULER_HEIGHT + 9
                page.mouse.click(vc_x, vc_y)
                page.wait_for_timeout(120)
                page.keyboard.press("0")
                _wait_for(
                    lambda: (
                        item
                        if (item := httpx.get(f"{base}/api/projects/{project.id}", timeout=1).json())["tracks"][0]["vocal_clips"][0]["disabled"] is True
                        else None
                    ),
                    message="Pressing 0 on selected VocalClip did not disable it",
                )
                page.keyboard.press("Delete")
                _wait_for(
                    lambda: (
                        item
                        if len((item := httpx.get(f"{base}/api/projects/{project.id}", timeout=1).json())["tracks"][0]["vocal_clips"]) == 0
                        else None
                    ),
                    message="Pressing Delete on selected VocalClip did not remove it",
                )

                # W16-D3-02: Click AudioClip (arms whole-clip range), Shift+drag header -> slips offset_ticks instead of range move;
                # click again + Ctrl+click header -> deselects cleanly instead of locking into range move.
                ac_x = arr_box["x"] + LABEL_WIDTH + 120
                ac_y = arr_box["y"] + RULER_HEIGHT + ROW_HEIGHT + 9
                page.mouse.click(ac_x, ac_y)
                page.wait_for_timeout(120)

                page.mouse.move(ac_x, ac_y)
                page.keyboard.down("Shift")
                page.mouse.down()
                page.mouse.move(ac_x + 70, ac_y, steps=6)
                page.mouse.up()
                page.keyboard.up("Shift")

                after_slip = _wait_for(
                    lambda: (
                        item
                        if (item := httpx.get(f"{base}/api/projects/{project.id}", timeout=1).json())["tracks"][1]["clips"][0]["offset_ticks"] != 480
                        else None
                    ),
                    message="Shift+drag on selected AudioClip header did not slip offset_ticks",
                )
                assert after_slip["tracks"][1]["clips"][0]["start_ticks"] == 0

                page.mouse.click(ac_x, ac_y)
                page.wait_for_timeout(100)
                page.keyboard.down("Control")
                page.mouse.click(ac_x, ac_y)
                page.keyboard.up("Control")
                page.wait_for_timeout(100)
                page.keyboard.press("Delete")
                page.wait_for_timeout(450)
                after_deselect = httpx.get(f"{base}/api/projects/{project.id}", timeout=1).json()
                assert len(after_deselect["tracks"][1]["clips"]) == 1
                assert not errors, f"Browser console errors recorded: {errors}"
            finally:
                browser.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=5)
        except Exception:
            server.kill()
