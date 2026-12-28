from __future__ import annotations

import asyncio
import io
import json
import os
import socket
import struct
import subprocess
import sys
import threading
import time
import zipfile
from pathlib import Path

import httpx
import pytest

from bdf_studio import mcp_server
from bdf_studio.core import diffsinger_library
from bdf_studio.core.models import Breath, Note, Project, Track, TrackType, VocalClip
from bdf_studio.core.project_store import ProjectStore
from bdf_studio.server import app as server_app
from tests.browser_utils import default_browser_executable

ROOT = Path(__file__).resolve().parent.parent
LABEL_WIDTH = 64
RULER_HEIGHT = 24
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


def test_diffsinger_safe_extract_zip_blocks_spoofed_size_and_member_limit(tmp_path, monkeypatch):
    payload = b"A" * 8192
    spoofed_zip = tmp_path / "spoofed.zip"
    with zipfile.ZipFile(spoofed_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("voice/data.bin", payload)

    raw = bytearray(spoofed_zip.read_bytes())
    uncompressed_marker = struct.pack("<I", len(payload))
    patched = raw.replace(uncompressed_marker, struct.pack("<I", 1))
    assert patched != raw, "expected to patch ZIP header/CD uncompressed size"
    spoofed_zip.write_bytes(patched)

    with pytest.raises((ValueError, zipfile.BadZipFile)):
        diffsinger_library._safe_extract_zip(spoofed_zip, tmp_path / "out_spoofed")

    declared_zip = tmp_path / "declared_64.zip"
    with zipfile.ZipFile(declared_zip, "w") as zf:
        zf.writestr("voice/data.bin", b"A" * 64)

    monkeypatch.setattr(diffsinger_library, "_MAX_UNZIP_BYTES", 4096)
    monkeypatch.setattr(zipfile.ZipFile, "open", lambda self, *a, **kw: io.BytesIO(b"A" * 512))
    with pytest.raises(ValueError, match="exceeds declared header size"):
        diffsinger_library._safe_extract_zip(declared_zip, tmp_path / "out_declared_mismatch")

    monkeypatch.setattr(diffsinger_library, "_MAX_UNZIP_BYTES", 100)
    with pytest.raises(ValueError, match="safety limit"):
        diffsinger_library._safe_extract_zip(declared_zip, tmp_path / "out_stream_limit")

    monkeypatch.undo()

    too_many_zip = tmp_path / "many.zip"
    with zipfile.ZipFile(too_many_zip, "w") as zf:
        for i in range(4):
            zf.writestr(f"voice/f{i}.txt", b"ok")
    monkeypatch.setattr(diffsinger_library, "_MAX_UNZIP_MEMBERS", 3)
    with pytest.raises(ValueError, match="too many entries"):
        diffsinger_library._safe_extract_zip(too_many_zip, tmp_path / "out_many")

    monkeypatch.setattr(diffsinger_library, "_MAX_UNZIP_MEMBERS", 10)
    monkeypatch.setattr(diffsinger_library, "_MAX_UNZIP_BYTES", 100)
    diffsinger_library._safe_extract_zip(too_many_zip, tmp_path / "out_ok")
    assert (tmp_path / "out_ok/voice/f3.txt").read_bytes() == b"ok"


def test_mcp_flash_generate_from_score_offloads_session_start_to_worker_thread(tmp_path, monkeypatch):
    store = ProjectStore(tmp_path / "projects")
    project = store.create("Round 14 MCP Offload")
    monkeypatch.setattr(mcp_server, "_store", lambda: store)
    monkeypatch.setattr(mcp_server, "_uploads", lambda: tmp_path / "uploads")
    monkeypatch.setattr(mcp_server, "_data_dir", lambda: tmp_path)
    monkeypatch.setattr(mcp_server, "_render_service", lambda: object())

    seen_threads: dict[str, int] = {}

    class FakeFlash:
        def wait_and_download(self, session_id: str, target: Path, fmt: str = "wav"):
            return {"status": "completed", "session_id": session_id, "path": str(target), "fmt": fmt}

    monkeypatch.setattr(mcp_server, "_flash_client", lambda: FakeFlash())

    def slow_start_session(*args, **kwargs):
        seen_threads["worker"] = threading.get_ident()
        time.sleep(0.18)
        return {"session": {"id": "sess_test_123456"}, "meta": {"duration": 4.0}}

    monkeypatch.setattr(mcp_server, "start_flash_project_session", slow_start_session)

    async def _run():
        seen_threads["loop"] = threading.get_ident()
        ticks = 0
        done = False

        async def _ticker():
            nonlocal ticks
            while not done:
                ticks += 1
                await asyncio.sleep(0.015)

        ticker_task = asyncio.create_task(_ticker())
        try:
            raw = await mcp_server.flash_generate_from_score(project.id, "pop song", duration=4.0)
        finally:
            done = True
            await ticker_task
        return json.loads(raw), ticks

    payload, ticks = asyncio.run(_run())
    assert payload["session"]["id"] == "sess_test_123456"
    assert seen_threads["worker"] != seen_threads["loop"], "start_flash_project_session blocked the MCP asyncio loop"
    assert ticks >= 5, f"expected concurrent event loop ticks while waiting, saw {ticks}"


def test_async_import_endpoints_offload_heavy_work_to_thread(tmp_path, monkeypatch):
    store = ProjectStore(tmp_path / "projects")
    monkeypatch.setattr(server_app, "store", store)
    monkeypatch.setattr(server_app, "publish_project", lambda *_args, **_kwargs: None)

    threads: dict[str, int] = {}

    def slow_midi_importer(path: Path, title: str = "Imported MIDI", **_kwargs):
        threads["worker"] = threading.get_ident()
        time.sleep(0.18)
        return Project(title=title)

    monkeypatch.setattr(server_app, "_import_midi_safe", slow_midi_importer)

    async def _run():
        threads["loop"] = threading.get_ident()
        ticks = 0
        done = False

        async def _ticker():
            nonlocal ticks
            while not done:
                ticks += 1
                await asyncio.sleep(0.015)

        ticker_task = asyncio.create_task(_ticker())
        try:
            transport = httpx.ASGITransport(app=server_app.app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                resp = await client.post(
                    "/api/import/midi",
                    files={"file": ("slow.mid", b"MThd\x00\x00\x00\x06\x00\x00\x00\x01\x01\xe0", "audio/midi")},
                )
        finally:
            done = True
            await ticker_task
        return resp, ticks

    resp, ticks = asyncio.run(_run())
    assert resp.status_code == 200
    assert resp.json()["title"] == "slow"
    assert threads["worker"] != threads["loop"], "/api/import/midi blocked the FastAPI asyncio event loop"
    assert ticks >= 5, f"expected concurrent event loop ticks during import, saw {ticks}"


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_round14_vocal_clip_drag_moves_breaths_and_cross_lane_scroll_e2e(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path(os.environ.get("BDF_STUDIO_CHROME") or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    data = tmp_path / "data"
    store = ProjectStore(data / "projects")
    project = Project(title="Round 14 Arrangement & Anchor Undo QA", ppq=PPQ, bpm=120.0)
    track = Track(name="Lead", type=TrackType.VOCAL, language="en")
    clip = VocalClip(name="Phrase", start_ticks=0, duration_ticks=1920)
    track.vocal_clips = [clip]
    track.notes = [Note(start_ticks=0, duration_ticks=480, pitch=72, lyric="la", clip_id=clip.id)]
    track.breaths = [Breath(start_ticks=240, duration_ticks=120, intensity=1.1)]
    project.tracks.append(track)
    store.save(project)

    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(data)
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    env["BDF_STUDIO_PORT"] = str(port)

    stdout = open(tmp_path / f"server-{port}.stdout.log", "w", encoding="utf-8")
    stderr = open(tmp_path / f"server-{port}.stderr.log", "w", encoding="utf-8")
    server = subprocess.Popen(
        [sys.executable, "-m", "bdf_studio.server.app"],
        cwd=ROOT,
        env=env,
        stdout=stdout,
        stderr=stderr,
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
                    " localStorage.setItem('bdf_studio_tempo_lane', 'on');"
                )
                page.goto(f"{base}/?round14-qa=1", wait_until="networkidle")
                page.wait_for_selector(".arrangement-view canvas", timeout=8000)

                # W14-D3-02: Dragging VocalClip header right shifts both vocal_clips[0] and in-span breath[0].
                arr_box = page.locator(".arrangement-view canvas").bounding_box()
                assert arr_box is not None
                drag_start_x = arr_box["x"] + LABEL_WIDTH + 90
                drag_header_y = arr_box["y"] + RULER_HEIGHT + 9
                page.mouse.move(drag_start_x, drag_header_y)
                page.mouse.down()
                page.mouse.move(drag_start_x + PX_PER_BEAT, drag_header_y, steps=6)
                page.mouse.up()

                saved = _wait_for(
                    lambda: (
                        item
                        if (item := httpx.get(f"{base}/api/projects/{project.id}", timeout=1).json())["tracks"][0]["vocal_clips"][0]["start_ticks"] >= 240
                        else None
                    ),
                    message="VocalClip header drag did not persist shifted start_ticks",
                )
                clip_delta = saved["tracks"][0]["vocal_clips"][0]["start_ticks"]
                assert saved["tracks"][0]["breaths"][0]["start_ticks"] == 240 + clip_delta

                # Reset scroll by verifying TempoLane canvas redraws immediately (<100ms, before 350ms settle) on Arrangement wheel.
                tempo_canvas = page.locator(".tempo-lane canvas").first
                before_tempo_png = tempo_canvas.evaluate("el => el.toDataURL()")
                page.mouse.move(arr_box["x"] + LABEL_WIDTH + 220, arr_box["y"] + 80)
                page.mouse.wheel(240, 0)
                page.wait_for_timeout(60)
                after_tempo_png = tempo_canvas.evaluate("el => el.toDataURL()")
                assert after_tempo_png != before_tempo_png, "TempoLane froze during horizontal scroll on ArrangementView (W14-D3-01)"
                page.mouse.wheel(-240, 0)
                page.wait_for_timeout(400)

                # W14-D2-01: Open PianoRoll Anchor session -> press ArrowRight -> two Undos revert nudge then anchor.
                page.wait_for_selector(".piano-roll-canvas", timeout=6000)
                roll_box = page.locator(".piano-roll-canvas").bounding_box()
                assert roll_box is not None
                page.locator("button[title*='Note Brush']").click()
                draw_x = roll_box["x"] + 160
                draw_y = roll_box["y"] + 210
                page.mouse.move(draw_x, draw_y)
                page.mouse.down()
                page.mouse.move(draw_x + 70, draw_y, steps=4)
                page.mouse.up()
                created_state = _wait_for(
                    lambda: (
                        item
                        if len((item := httpx.get(f"{base}/api/projects/{project.id}", timeout=1).json())["tracks"][0]["notes"]) == 2
                        else None
                    ),
                    message="Note Brush did not create second note",
                )
                drawn_note = max(created_state["tracks"][0]["notes"], key=lambda n: n["start_ticks"] if n["id"] != track.notes[0].id else -1)
                initial_start = drawn_note["start_ticks"]

                page.locator("button[title*='Per-note pitch anchors']").click()
                page.mouse.dblclick(draw_x + 35, draw_y)
                page.wait_for_timeout(120)
                page.keyboard.press("ArrowRight")

                def _check_nudged():
                    item = httpx.get(f"{base}/api/projects/{project.id}", timeout=1).json()
                    note = next(x for x in item["tracks"][0]["notes"] if x["id"] == drawn_note["id"])
                    if note["start_ticks"] > initial_start and len(note.get("pitch_curve", [])) >= 1:
                        return item
                    return None

                nudged_state = _wait_for(
                    _check_nudged,
                    message="ArrowRight after opening Anchor session did not persist both anchor and nudge",
                )
                assert len(next(x for x in nudged_state["tracks"][0]["notes"] if x["id"] == drawn_note["id"])["pitch_curve"]) >= 1

                def _check_reverted():
                    item = httpx.get(f"{base}/api/projects/{project.id}", timeout=1).json()
                    note = next(x for x in item["tracks"][0]["notes"] if x["id"] == drawn_note["id"])
                    return item if note["start_ticks"] == initial_start else None

                undo_btn = page.get_by_test_id("undo-button")
                undo_btn.click()
                reverted_nudge = _wait_for(
                    _check_reverted,
                    message="First undo did not revert ArrowRight nudge cleanly",
                )
                assert len(next(x for x in reverted_nudge["tracks"][0]["notes"] if x["id"] == drawn_note["id"])["pitch_curve"]) >= 1

                undo_btn.click()
                _wait_for(
                    lambda: len(next(x for x in httpx.get(f"{base}/api/projects/{project.id}", timeout=1).json()["tracks"][0]["notes"] if x["id"] == drawn_note["id"]).get("pitch_curve", [])) == 0,
                    message="Second undo did not revert outer Anchor session baseline (W14-D2-01)",
                )
                assert errors == [], f"Unexpected browser console errors: {errors}"
                ctx.close()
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
