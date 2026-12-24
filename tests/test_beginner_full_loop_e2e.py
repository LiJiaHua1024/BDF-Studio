from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest
import yaml

from tests.browser_utils import default_browser_executable, loopback_auth_headers

ROOT = Path(__file__).resolve().parent.parent


def _unused_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _wait_health(base: str) -> None:
    deadline = time.time() + 25.0
    while time.time() < deadline:
        try:
            if httpx.get(f"{base}/api/health", timeout=0.5, headers=loopback_auth_headers()).status_code == 200:
                return
        except Exception:
            time.sleep(0.1)
    raise RuntimeError("server did not start")


def _write_ready_diffsinger_bank(data_dir: Path) -> None:
    vb = data_dir / "diffsinger" / "voicebanks" / "BeginnerTestBank"
    voc = vb / "vocoder"
    voc.mkdir(parents=True, exist_ok=True)
    (vb / "character.yaml").write_text(yaml.safe_dump({"name": "Beginner Test Bank"}), encoding="utf-8")
    (vb / "phonemes.json").write_text(json.dumps({"SP": 0, "AP": 1, "zh/a": 2}), encoding="utf-8")
    (vb / "languages.json").write_text(json.dumps({"zh": 1}), encoding="utf-8")
    (vb / "dsdict-zh.yaml").write_text(
        yaml.safe_dump({"symbols": [{"symbol": "zh/a", "type": "vowel"}], "entries": [{"grapheme": "a", "phonemes": ["zh/a"]}]}),
        encoding="utf-8",
    )
    (vb / "acoustic.onnx").write_bytes(b"FAKE_ONNX")
    (voc / "model.onnx").write_bytes(b"FAKE_VOC")
    (voc / "vocoder.yaml").write_text(
        yaml.safe_dump({
            "name": "BeginnerTestVocoder",
            "model": "model.onnx",
            "sample_rate": 44100,
            "hop_size": 512,
            "win_size": 2048,
            "fft_size": 2048,
            "num_mel_bins": 128,
            "mel_base": "e",
        }),
        encoding="utf-8",
    )
    (vb / "dsconfig.yaml").write_text(
        yaml.safe_dump({
            "acoustic": "acoustic.onnx",
            "phonemes": "phonemes.json",
            "languages": "languages.json",
            "vocoder": "vocoder",
            "sample_rate": 44100,
            "hop_size": 512,
            "win_size": 2048,
            "fft_size": 2048,
            "num_mel_bins": 128,
            "mel_base": "e",
        }),
        encoding="utf-8",
    )


def _poll_track_state(base: str, project_id: str, predicate, timeout_s: float = 10.0) -> dict:
    deadline = time.time() + timeout_s
    last_payload: dict | None = None
    while time.time() < deadline:
        resp = httpx.get(f"{base}/api/projects/{project_id}", timeout=2.0, headers=loopback_auth_headers())
        if resp.status_code == 200:
            payload = resp.json()
            last_payload = payload
            if predicate(payload):
                return payload
        time.sleep(0.15)
    raise AssertionError(f"Timed out waiting for expected project state; last={last_payload}")


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_beginner_full_loop_drawing_lyrics_render_and_playback_e2e(tmp_path: Path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or "").strip() or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    data_dir = tmp_path / "data"
    _write_ready_diffsinger_bank(data_dir)
    port = _unused_port()
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(data_dir)
    env["BDF_STUDIO_PORT"] = str(port)
    env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
    server = subprocess.Popen(
        [sys.executable, "-m", "bdf_studio.server.app"],
        cwd=ROOT,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    base = f"http://127.0.0.1:{port}"
    try:
        _wait_health(base)
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            page = browser.new_page(viewport={"width": 1400, "height": 900})
            console_errors: list[str] = []
            page_errors: list[str] = []
            http_errors: list[tuple[int, str]] = []

            page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
            page.on("pageerror", lambda err: page_errors.append(str(err)))
            page.on(
                "response",
                lambda resp: http_errors.append((resp.status, resp.url))
                if resp.status >= 400 and "/favicon" not in resp.url
                else None,
            )

            # 1. Fresh app boot with zero seeded notes (dismiss First Run Welcome card if visible)
            page.goto(base, wait_until="networkidle")
            welcome_close = page.locator(".first-run-welcome-close")
            if welcome_close.count() > 0 and welcome_close.first.is_visible():
                welcome_close.first.click()
                page.wait_for_selector(".first-run-welcome", state="detached", timeout=5000)

            page.wait_for_selector(".piano-roll-canvas", timeout=8000)
            projects = httpx.get(f"{base}/api/projects", timeout=2.0, headers=loopback_auth_headers()).json()
            assert len(projects) == 1
            project_id = projects[0]["id"]

            canvas = page.locator(".piano-roll-canvas")
            box = canvas.bounding_box()
            assert box is not None
            key_w = 64
            ruler_h = 30
            row_h = 15
            px_per_beat = 112

            def row_mid_y(pitch: int) -> float:
                # Default topPitch=79
                return box["y"] + ruler_h + (79 - pitch) * row_h + row_h * 0.65

            def tick_x(ticks: int) -> float:
                return box["x"] + key_w + (ticks / 480.0) * px_per_beat

            # 2. Switch to Pencil (B) and draw 3 notes in the lower half of visible rows (tests Math.floor fix!)
            page.keyboard.press("b")
            page.wait_for_timeout(60)
            drawn_specs = [
                (480, 71, 24),   # Beat 1, B4 (71)
                (960, 69, 24),   # Beat 2, A4 (69)
                (1440, 67, 24),  # Beat 3, G4 (67)
            ]
            for start_t, pitch, drag_dx in drawn_specs:
                x = tick_x(start_t) + 4
                y = row_mid_y(pitch)
                page.mouse.move(x, y)
                page.mouse.down()
                page.mouse.move(x + drag_dx, y, steps=3)
                page.mouse.up()
                page.wait_for_timeout(60)

            if page.locator(".lyric-editor").count() > 0:
                page.keyboard.press("Escape")
                page.wait_for_timeout(60)

            state = _poll_track_state(base, project_id, lambda d: len(d["tracks"][0]["notes"]) == 3)
            notes = sorted(state["tracks"][0]["notes"], key=lambda n: n["start_ticks"])
            assert [n["pitch"] for n in notes] == [71, 69, 67]
            assert all(n["lyric"] == "啦" for n in notes), notes
            assert len(state["tracks"][0]["vocal_clips"]) == 1
            assert all(n["clip_id"] == state["tracks"][0]["vocal_clips"][0]["id"] for n in notes)

            # 3. Multi-syllable Tab + '嗯' interjection without wiping Note 2 or 422 crash
            page.mouse.dblclick(tick_x(480) + 10, row_mid_y(71))
            lyric_input = page.locator(".lyric-editor")
            lyric_input.wait_for(state="visible", timeout=4000)
            lyric_input.fill("你好")
            lyric_input.press("Tab")
            lyric_input.wait_for(state="visible", timeout=4000)
            assert lyric_input.input_value() == "好"
            lyric_input.press("Tab")
            lyric_input.wait_for(state="visible", timeout=4000)
            lyric_input.fill("嗯")
            lyric_input.press("Enter")
            lyric_input.wait_for(state="detached", timeout=4000)

            state = _poll_track_state(
                base,
                project_id,
                lambda d: [n["lyric"] for n in sorted(d["tracks"][0]["notes"], key=lambda x: x["start_ticks"])] == ["你", "好", "嗯"],
            )

            # 4. Double-click empty grid in Select (V) creates 60-tick note, center move & resize do not jump backward
            page.keyboard.press("v")
            page.wait_for_timeout(60)
            dbl_x = tick_x(1920) + 4
            dbl_y = row_mid_y(72)
            page.mouse.dblclick(dbl_x, dbl_y)
            if page.locator(".lyric-editor").count() > 0:
                page.keyboard.press("Escape")
                page.wait_for_timeout(60)
            state = _poll_track_state(base, project_id, lambda d: len(d["tracks"][0]["notes"]) == 4)
            fourth = sorted(state["tracks"][0]["notes"], key=lambda n: n["start_ticks"])[3]
            assert fourth["duration_ticks"] == 60
            assert fourth["pitch"] == 72

            # Drag right edge outward (+24px) cleanly without negative maxShrink glitch
            fourth_x = tick_x(fourth["start_ticks"])
            fourth_w = (fourth["duration_ticks"] / 480.0) * px_per_beat
            page.mouse.move(fourth_x + fourth_w - 1, dbl_y)
            page.mouse.down()
            page.mouse.move(fourth_x + fourth_w + 26, dbl_y, steps=4)
            page.mouse.up()
            state = _poll_track_state(
                base,
                project_id,
                lambda d: sorted(d["tracks"][0]["notes"], key=lambda n: n["start_ticks"])[3]["duration_ticks"] >= 120,
            )

            # 5. Eraser (E) deletes ONLY the 4th note and preserves Notes 1-3!
            page.keyboard.press("e")
            page.wait_for_timeout(60)
            page.mouse.click(tick_x(1920) + 10, dbl_y)
            state = _poll_track_state(base, project_id, lambda d: len(d["tracks"][0]["notes"]) == 3)
            d_notes = sorted(state["tracks"][0]["notes"], key=lambda x: x["start_ticks"])
            assert [n["lyric"] for n in d_notes] == ["你", "好", "嗯"], d_notes

            # 6. Drag Note 2 over Note 1 and pause >350ms mid-drag -> ZERO 422 errors & dragged note wins overlap!
            page.keyboard.press("v")
            page.wait_for_timeout(60)
            page.mouse.move(tick_x(960) + 10, row_mid_y(69))
            page.mouse.down()
            page.mouse.move(tick_x(480) + 10, row_mid_y(69), steps=5)
            page.wait_for_timeout(380)
            assert not http_errors, f"Mid-drag autosave triggered HTTP error: {http_errors}"
            page.mouse.up()
            state = _poll_track_state(
                base,
                project_id,
                lambda d: any(n["lyric"] == "好" and n["start_ticks"] == 480 for n in d["tracks"][0]["notes"]),
            )
            assert len(state["tracks"][0]["notes"]) == 2

            # 7. Right-click canvas -> ZERO NotFoundError pageerror
            page.mouse.click(tick_x(2400), row_mid_y(69), button="right")
            page.wait_for_timeout(80)
            page.keyboard.press("Escape")
            assert not page_errors, f"Right-click produced JS pageerror: {page_errors}"

            # 8. Double-click vocal clip in ArrangementView -> notes do NOT vanish & NO conflict banner
            arr_box = page.locator(".arrangement-view canvas").bounding_box()
            assert arr_box is not None
            page.mouse.dblclick(arr_box["x"] + 64 + px_per_beat + 30, arr_box["y"] + 45)
            page.wait_for_timeout(350)
            assert page.locator(".conflict-banner").count() == 0
            after_arr = httpx.get(f"{base}/api/projects/{project_id}", timeout=2.0, headers=loopback_auth_headers()).json()
            assert len(after_arr["tracks"][0]["notes"]) == 2

            # 9. Type a new lyric and IMMEDIATELY click Render vocal (tests save flush before POST /render/vocal!)
            page.mouse.dblclick(tick_x(480) + 10, row_mid_y(69))
            lyric_input = page.locator(".lyric-editor")
            lyric_input.wait_for(state="visible", timeout=4000)
            lyric_input.fill("天")
            lyric_input.press("Enter")
            lyric_input.wait_for(state="detached", timeout=4000)

            render_pill = page.locator(".v2-vocal-status-pill.is-action").first
            render_pill.wait_for(state="visible", timeout=4000)
            render_pill.click()

            rendered_state = _poll_track_state(
                base,
                project_id,
                lambda d: bool(d["tracks"][0].get("render_path")),
                timeout_s=25.0,
            )
            assert any(n["lyric"] == "天" for n in rendered_state["tracks"][0]["notes"])
            assert page.locator(".conflict-banner").count() == 0

            # 10. Play/Pause then erase remaining notes -> zero errors
            page.keyboard.press("Space")
            page.wait_for_timeout(200)
            page.keyboard.press("Space")
            page.keyboard.press("Control+a")
            page.keyboard.press("Delete")
            _poll_track_state(base, project_id, lambda d: len(d["tracks"][0]["notes"]) == 0)

            assert not page_errors, f"Uncaught JS pageerror(s): {page_errors}"
            assert not console_errors, f"Console error(s): {console_errors}"
            assert not http_errors, f"HTTP error(s): {http_errors}"
            browser.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=5)
        except subprocess.TimeoutExpired:
            server.kill()
