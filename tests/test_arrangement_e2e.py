import os
import re
import subprocess
import sys
import time
from pathlib import Path

import httpx
import numpy as np
import pytest
import soundfile as sf

from bdf_studio.core.models import AudioClip, Project, Track, TrackType
from bdf_studio.core.project_store import ProjectStore
from tests.browser_utils import default_browser_executable, loopback_auth_headers

ROOT = Path(__file__).resolve().parent.parent


def wait_health(base: str):
    deadline = time.time() + 10
    while time.time() < deadline:
        try:
            if httpx.get(f"{base}/api/health", timeout=0.5, headers=loopback_auth_headers()).status_code == 200:
                return
        except Exception:
            time.sleep(0.1)
    raise RuntimeError("server did not start")


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_arrangement_decodes_waveform_and_drags_audio_clip_independently(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    data = tmp_path / "data"
    render_dir = data / "renders" / "fixture_project"
    render_dir.mkdir(parents=True)
    sr = 48000
    t = np.arange(sr * 2) / sr
    # Test-only fixture audio: deliberately asymmetric so decoded peaks differ across time.
    audio = np.column_stack(
        [
            np.sin(2 * np.pi * 220 * t) * np.linspace(0.05, 0.9, len(t)),
            np.sin(2 * np.pi * 220 * t) * np.linspace(0.05, 0.9, len(t)),
        ]
    ).astype(np.float32)
    wav = render_dir / "clip.wav"
    sf.write(wav, audio, sr)

    project = Project(title="Arrangement E2E")
    project.add_track(Track(name="Lead Vocal"))
    bgm = project.add_track(Track(name="BGM", type=TrackType.ACCOMPANIMENT, color="#2fb996"))
    bgm.clips.append(AudioClip(path=str(wav), start_ticks=0, duration_ticks=1920, label="fixture"))
    store = ProjectStore(data / "projects")
    store.save(project)

    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(data)
    env["BDF_STUDIO_PORT"] = "8798"
    server = subprocess.Popen(
        [sys.executable, "-m", "bdf_studio.server.app"],
        cwd=ROOT,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    base = "http://127.0.0.1:8798"
    try:
        wait_health(base)
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            page = browser.new_page(viewport={"width": 1400, "height": 900})
            errors = []
            page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
            page.goto(base, wait_until="networkidle")
            page.wait_for_timeout(1400)
            box = page.locator(".arrangement-view canvas").bounding_box()
            assert box
            waveform_pixels = page.evaluate(
                """() => {
                  const canvas = document.querySelector('.arrangement-view canvas')
                  const ctx = canvas.getContext('2d')
                  const data = ctx.getImageData(11, 120, 420, 15).data
                  let count = 0
                  for (let i = 0; i < data.length; i += 4) {
                    const darkStroke = data[i] < 80 && data[i + 1] < 100 && data[i + 2] < 90
                    const lightStroke = data[i] < 160 && data[i + 1] > 145 && data[i + 2] > 105
                    if (darkStroke || lightStroke) count++
                  }
                  return count
                }"""
            )
            assert waveform_pixels > 80  # decoded waveform strokes inside the clip interior

            # BGM is the second row; dragging 100px at 112px/beat snaps to +480 ticks.
            page.mouse.move(box["x"] + 156, box["y"] + 95)
            page.mouse.down()
            page.mouse.move(box["x"] + 256, box["y"] + 95, steps=5)
            page.mouse.up()
            saved = {}
            for _ in range(30):
                saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
                if saved["tracks"][1]["clips"][0]["start_ticks"] == 480:
                    break
                page.wait_for_timeout(100)
            assert saved["tracks"][1]["clips"][0]["start_ticks"] == 480

            page.evaluate(
                """() => {
                  window.__bdfStudioStarts = []
                  window.__bdfStudioOriginalStart ||= AudioBufferSourceNode.prototype.start
                  const original = window.__bdfStudioOriginalStart
                  AudioBufferSourceNode.prototype.start = function(when = 0, offset = 0, duration) {
                    window.__bdfStudioStarts.push({ when, offset, duration, now: this.context.currentTime })
                    return original.call(this, when, offset, duration)
                  }
                }"""
            )
            page.locator('.play-button').click()
            page.wait_for_timeout(350)
            page.locator('.play-button').click()
            starts = page.evaluate("() => window.__bdfStudioStarts")
            assert starts and abs((starts[0]["when"] - starts[0]["now"]) - 0.5) < 0.2
            assert starts[0]["offset"] == 0

            page.mouse.move(box["x"] + 256, box["y"] + 95)
            page.mouse.down()
            page.mouse.move(box["x"] + 156, box["y"] + 95, steps=5)
            page.mouse.up()
            page.wait_for_timeout(650)
            saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
            assert saved["tracks"][1]["clips"][0]["start_ticks"] == 0

            # Drag clip fade handles on the clip body top edge: half a beat inward on both sides.
            # Stage 4A draws the handles below the 19px clip header (rowY + 22 + 2).
            box = page.locator(".arrangement-view canvas").bounding_box()
            assert box
            fade_y = box["y"] + 86 + 27
            page.mouse.move(box["x"], fade_y)
            page.mouse.down()
            page.mouse.move(box["x"] + 56, fade_y, steps=4)
            page.mouse.up()
            page.mouse.move(box["x"] + 448, fade_y)
            page.mouse.down()
            page.mouse.move(box["x"] + 392, fade_y, steps=4)
            page.mouse.up()
            page.wait_for_timeout(650)
            saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
            clip = saved["tracks"][1]["clips"][0]
            assert (clip["fade_in_ticks"], clip["fade_out_ticks"]) == (240, 240)

            # The visible inner endpoint of the fade slope is itself draggable.
            page.mouse.move(box["x"] + 56, fade_y)
            page.mouse.down()
            page.mouse.move(box["x"] + 112, fade_y, steps=3)
            page.mouse.up()
            page.wait_for_timeout(450)
            saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
            assert saved["tracks"][1]["clips"][0]["fade_in_ticks"] == 480
            page.mouse.move(box["x"] + 112, fade_y)
            page.mouse.down()
            page.mouse.move(box["x"] + 56, fade_y, steps=3)
            page.mouse.up()
            page.wait_for_timeout(450)

            page.mouse.click(box["x"] + 156, box["y"] + 95, button="right")
            page.get_by_role("button", name="Open audio editor").click()
            gain_input = page.locator(".audio-clip-editor-controls input").first
            gain_input.fill("-6")
            saved = {}
            for _ in range(30):
                saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
                if saved["tracks"][1]["clips"][0]["gain_db"] == -6:
                    break
                page.wait_for_timeout(100)
            assert saved["tracks"][1]["clips"][0]["gain_db"] == -6
            gain_input.fill("0")
            page.get_by_role("button", name="Close").click()
            # The BGM row label now lives in the track rail beside the canvas.
            page.locator(f'[data-track-id="{bgm.id}"] .track-name').first.click()

            page.locator('button[title="Stop"]').click()
            page.wait_for_timeout(100)
            page.evaluate(
                """() => {
                  window.__bdfStudioRampCount = 0
                  window.__bdfStudioOriginalRamp ||= AudioParam.prototype.linearRampToValueAtTime
                  const original = window.__bdfStudioOriginalRamp
                  AudioParam.prototype.linearRampToValueAtTime = function(value, endTime) {
                    window.__bdfStudioRampCount++
                    return original.call(this, value, endTime)
                  }
                }"""
            )
            page.locator('.play-button').click()
            page.wait_for_timeout(180)
            page.locator('.play-button').click()
            assert page.evaluate("() => window.__bdfStudioRampCount") >= 2

            # Trim the right edge inward by one beat, then the left edge inward by one beat.
            page.mouse.move(box["x"] + 448, box["y"] + 120)
            page.mouse.down()
            page.mouse.move(box["x"] + 336, box["y"] + 120, steps=4)
            page.mouse.up()
            page.wait_for_timeout(500)
            saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
            assert saved["tracks"][1]["clips"][0]["duration_ticks"] == 1440

            page.mouse.move(box["x"], box["y"] + 120)
            page.mouse.down()
            page.mouse.move(box["x"] + 112, box["y"] + 120, steps=4)
            page.mouse.up()
            page.wait_for_timeout(500)
            saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
            clip = saved["tracks"][1]["clips"][0]
            assert (clip["start_ticks"], clip["offset_ticks"], clip["duration_ticks"]) == (480, 480, 960)

            # Splitting at the center preserves source-time continuity across the two clips.
            page.mouse.click(box["x"] + 224, box["y"] + 95, button="right")
            page.locator(".arrangement-context-menu button", has_text="Split at cursor").click()
            page.wait_for_timeout(650)
            saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
            clips = saved["tracks"][1]["clips"]
            assert len(clips) == 2
            assert [(c["start_ticks"], c["offset_ticks"], c["duration_ticks"]) for c in clips] == [
                (480, 480, 480),
                (960, 960, 480),
            ]
            assert [(c["fade_in_ticks"], c["fade_out_ticks"]) for c in clips] == [(240, 0), (0, 240)]

            page.locator('button[title="Stop"]').click()
            page.wait_for_timeout(100)
            page.evaluate(
                """() => {
                  window.__bdfStudioStarts = []
                  window.__bdfStudioOriginalStart ||= AudioBufferSourceNode.prototype.start
                  const original = window.__bdfStudioOriginalStart
                  AudioBufferSourceNode.prototype.start = function(when = 0, offset = 0, duration) {
                    window.__bdfStudioStarts.push({ when, offset, duration, now: this.context.currentTime })
                    return original.call(this, when, offset, duration)
                  }
                }"""
            )
            page.locator('.play-button').click()
            page.wait_for_timeout(300)
            page.locator('.play-button').click()
            starts = page.evaluate("() => window.__bdfStudioStarts")
            assert len(starts) == 2
            assert abs((starts[0]["when"] - starts[0]["now"]) - 0.5) < 0.2
            assert abs(starts[0]["offset"] - 0.5) < 0.03
            assert abs(starts[0]["duration"] - 0.5) < 0.03
            assert abs((starts[1]["when"] - starts[1]["now"]) - 1.0) < 0.2
            assert abs(starts[1]["offset"] - 1.0) < 0.03
            assert abs(starts[1]["duration"] - 0.5) < 0.03

            # Drag the second clip half a beat backward so it overlaps the first.
            # The overlap is automatically rendered as an equal-power crossfade.
            page.mouse.move(box["x"] + 256, box["y"] + 95)
            page.mouse.down()
            page.mouse.move(box["x"] + 200, box["y"] + 95, steps=4)
            page.mouse.up()
            page.wait_for_timeout(650)
            saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
            clips = saved["tracks"][1]["clips"]
            assert [c["start_ticks"] for c in clips] == [480, 720]
            cyan_pixels = page.evaluate(
                """() => {
                  const canvas = document.querySelector('.arrangement-view canvas')
                  const ctx = canvas.getContext('2d')
                  const data = ctx.getImageData(168, 116, 56, 26).data
                  let count = 0
                  for (let i = 0; i < data.length; i += 4) {
                    if (data[i] < 150 && data[i + 1] > 120 && data[i + 2] > 160) count++
                  }
                  return count
                }"""
            )
            assert cyan_pixels > 10
            page.locator('button[title="Stop"]').click()
            page.wait_for_timeout(100)
            page.evaluate(
                """() => {
                  window.__bdfStudioRampCount = 0
                  window.__bdfStudioOriginalRamp ||= AudioParam.prototype.linearRampToValueAtTime
                  const original = window.__bdfStudioOriginalRamp
                  AudioParam.prototype.linearRampToValueAtTime = function(value, endTime) {
                    window.__bdfStudioRampCount++
                    return original.call(this, value, endTime)
                  }
                }"""
            )
            page.locator('.play-button').click()
            page.wait_for_timeout(180)
            page.locator('.play-button').click()
            assert page.evaluate("() => window.__bdfStudioRampCount") >= 10

            # Clip context operations copy/paste across empty space, duplicate, and delete.
            page.mouse.click(box["x"] + 236, box["y"] + 95, button="right")
            page.locator(".arrangement-context-menu button", has_text="Copy").click()
            page.mouse.click(box["x"] + 556, box["y"] + 95, button="right")
            page.locator(".arrangement-context-menu button", has_text="Paste copied part at cursor").click()
            page.wait_for_timeout(650)
            saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
            clips = saved["tracks"][1]["clips"]
            assert len(clips) == 3
            pasted = clips[-1]
            assert pasted["start_ticks"] == 2400
            assert (pasted["offset_ticks"], pasted["duration_ticks"]) == (960, 480)

            page.mouse.click(box["x"] + 616, box["y"] + 95, button="right")
            page.locator(".arrangement-context-menu button", has_text="Duplicate").click()
            page.wait_for_timeout(650)
            saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
            clips = saved["tracks"][1]["clips"]
            assert len(clips) == 4
            assert clips[-1]["start_ticks"] == 2880

            page.mouse.click(box["x"] + 728, box["y"] + 95, button="right")
            page.locator(".arrangement-context-menu").get_by_role("button", name=re.compile(r"^Delete\b")).click()
            page.wait_for_timeout(650)
            saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
            assert len(saved["tracks"][1]["clips"]) == 3
            page.keyboard.press("Control+z")
            page.wait_for_timeout(650)
            saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
            assert len(saved["tracks"][1]["clips"]) == 4
            page.keyboard.press("Control+y")
            page.wait_for_timeout(650)
            saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
            assert len(saved["tracks"][1]["clips"]) == 3
            assert errors == []
            browser.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=5)
        except subprocess.TimeoutExpired:
            server.kill()


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_vocal_clip_creation_and_editor_membership_browser_slice(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(tmp_path / "data")
    env["BDF_STUDIO_PORT"] = "8856"
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = "http://127.0.0.1:8856"
    try:
        wait_health(base)
        project = httpx.post(f"{base}/api/projects", json={"title": "Vocal clips QA"}, headers=loopback_auth_headers()).json()
        track = project["tracks"][0]

        def state():
            return httpx.get(f"{base}/api/projects/{project['id']}", headers=loopback_auth_headers()).json()

        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            page = browser.new_page(viewport={"width": 1400, "height": 900})
            errors = []
            page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
            page.goto(base, wait_until="networkidle")
            page.locator(f'[data-track-id="{track["id"]}"] .track-name').click()
            page.wait_for_selector(".arrangement-view canvas", timeout=5000)
            page.wait_for_timeout(400)
            arrangement = page.locator(".arrangement-view canvas").first.bounding_box()
            assert arrangement

            # Double-click two empty Vocal Track regions. ACE documents empty-lane
            # double-click creation; one-bar default length is an explicit BDF Studio choice.
            page.mouse.dblclick(arrangement["x"] + 236, arrangement["y"] + 41)
            page.wait_for_timeout(600)
            page.mouse.dblclick(arrangement["x"] + 736, arrangement["y"] + 41)
            page.wait_for_timeout(700)
            clips = state()["tracks"][0].get("vocal_clips") or []
            assert len(clips) == 2
            first_clip, second_clip = clips
            assert all(clip["id"].startswith("vocalclip_") for clip in clips)

            # The second clip is active after creation. Create a note inside its
            # arrangement-time extent in the open clip editor.
            page.wait_for_selector(".piano-roll-canvas", timeout=5000)
            piano = page.locator(".piano-roll-canvas").bounding_box()
            assert piano

            def create_note(x, y=128):
                before_notes = len(state()["tracks"][0]["notes"])
                page.mouse.move(piano["x"] + x, piano["y"] + y)
                page.mouse.down()
                page.mouse.up()
                page.mouse.down()
                page.mouse.up()
                for _ in range(30):
                    if len(state()["tracks"][0]["notes"]) > before_notes:
                        break
                    page.wait_for_timeout(100)
                page.keyboard.press("Escape")

            create_note(810)
            notes = state()["tracks"][0]["notes"]
            assert len(notes) == 1
            assert notes[0]["clip_id"] == second_clip["id"]

            # Re-open the first clip and create a note there; membership follows the
            # durable clip rather than becoming a track-global pseudo-group.
            page.mouse.dblclick(arrangement["x"] + 266, arrangement["y"] + 41)
            page.wait_for_timeout(500)
            create_note(340, y=143)
            notes = sorted(state()["tracks"][0]["notes"], key=lambda note: note["start_ticks"])
            assert len(notes) == 2
            assert notes[0]["clip_id"] == first_clip["id"]
            assert notes[1]["clip_id"] == second_clip["id"]
            assert notes[0]["clip_id"] != notes[1]["clip_id"]
            assert first_clip["start_ticks"] <= notes[0]["start_ticks"] < first_clip["start_ticks"] + first_clip["duration_ticks"]
            assert second_clip["start_ticks"] <= notes[1]["start_ticks"] < second_clip["start_ticks"] + second_clip["duration_ticks"]

            # Active-clip bulk editing is a safety boundary: Ctrl+A/Delete in the
            # second clip must not invisibly select/delete the first clip's note.
            page.mouse.dblclick(arrangement["x"] + 736, arrangement["y"] + 41)
            page.wait_for_timeout(500)
            page.keyboard.press("Control+a")
            page.keyboard.press("Delete")
            page.wait_for_timeout(600)
            remaining = state()["tracks"][0]["notes"]
            assert len(remaining) == 1
            assert remaining[0]["clip_id"] == first_clip["id"]
            page.keyboard.press("Control+z")
            page.wait_for_timeout(600)
            assert len(state()["tracks"][0]["notes"]) == 2

            page.reload(wait_until="networkidle")
            page.wait_for_timeout(700)
            reloaded = state()["tracks"][0]
            assert len(reloaded.get("vocal_clips") or []) == 2
            assert len(reloaded["notes"]) == 2
            assert {note["clip_id"] for note in reloaded["notes"]} == {first_clip["id"], second_clip["id"]}
            assert not errors, errors[:3]
            browser.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=5)
        except subprocess.TimeoutExpired:
            server.kill()


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_vocal_clip_move_and_color_browser_slice(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(tmp_path / "data")
    env["BDF_STUDIO_PORT"] = "8857"
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = "http://127.0.0.1:8857"
    try:
        wait_health(base)
        project = httpx.post(f"{base}/api/projects", json={"title": "Vocal clip ops QA"}, headers=loopback_auth_headers()).json()
        first_track = project["tracks"][0]
        httpx.post(f"{base}/api/projects/{project['id']}/tracks", json={"name": "Harmony", "type": "vocal", "language": "zh", "color": "#2fb996"}, headers=loopback_auth_headers()).json()

        def state():
            return httpx.get(f"{base}/api/projects/{project['id']}", headers=loopback_auth_headers()).json()

        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            page = browser.new_page(viewport={"width": 1400, "height": 900})
            errors = []
            page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
            page.goto(base, wait_until="networkidle")
            page.locator(f'[data-track-id="{first_track["id"]}"] .track-name').click()
            page.wait_for_selector(".arrangement-view canvas", timeout=5000)
            page.wait_for_timeout(400)
            arrangement = page.locator(".arrangement-view canvas").first.bounding_box()
            assert arrangement

            page.mouse.dblclick(arrangement["x"] + 236, arrangement["y"] + 41)
            clips = []
            for _ in range(30):
                clips = state()["tracks"][0].get("vocal_clips") or []
                if len(clips) == 1:
                    break
                page.wait_for_timeout(100)
            assert len(clips) == 1
            clip = clips[0]

            page.wait_for_selector(".piano-roll-canvas", timeout=5000)
            piano = page.locator(".piano-roll-canvas").bounding_box()
            assert piano
            x = piano["x"] + 340
            y = piano["y"] + 128
            page.mouse.move(x, y)
            page.mouse.down()
            page.mouse.up()
            page.mouse.down()
            page.mouse.up()
            for _ in range(30):
                if state()["tracks"][0]["notes"]:
                    break
                page.wait_for_timeout(100)
            page.keyboard.press("Escape")
            before = state()["tracks"][0]
            note = before["notes"][0]
            assert note["clip_id"] == clip["id"]

            # Horizontal body drag moves the durable boundary and member notes by the
            # same committed delta in one operation.
            page.mouse.move(arrangement["x"] + 266, arrangement["y"] + 38)
            page.mouse.down()
            page.mouse.move(arrangement["x"] + 366, arrangement["y"] + 38, steps=6)
            page.mouse.up()
            page.wait_for_timeout(700)
            moved_state = state()["tracks"][0]
            moved_clip = moved_state["vocal_clips"][0]
            moved_note = moved_state["notes"][0]
            clip_delta = moved_clip["start_ticks"] - clip["start_ticks"]
            assert clip_delta > 0
            assert moved_note["start_ticks"] - note["start_ticks"] == clip_delta
            assert moved_note["clip_id"] == clip["id"]

            # Vertical drag transfers the same durable clip and its member notes to
            # the next vocal lane rather than copying or orphaning them.
            page.mouse.move(arrangement["x"] + 366, arrangement["y"] + 38)
            page.mouse.down()
            page.mouse.move(arrangement["x"] + 366, arrangement["y"] + 110, steps=6)
            page.mouse.up()
            page.wait_for_timeout(800)
            lanes = state()["tracks"]
            assert not lanes[0].get("vocal_clips")
            assert not lanes[0]["notes"]
            assert len(lanes[1].get("vocal_clips") or []) == 1
            assert lanes[1]["vocal_clips"][0]["id"] == clip["id"]
            assert len(lanes[1]["notes"]) == 1
            assert lanes[1]["notes"][0]["clip_id"] == clip["id"]
            assert lanes[1]["notes"][0]["start_ticks"] == moved_note["start_ticks"]

            # The clip context menu exposes real clip color state, not a dead swatch.
            page.mouse.click(arrangement["x"] + 366, arrangement["y"] + 117, button="right")
            page.wait_for_selector(".arrangement-context-menu", timeout=3000)
            assert page.locator(".arrangement-context-menu button", has_text="Open vocal editor").count() == 1
            page.locator(".clip-color-menu .track-color-swatch").first.click()
            page.wait_for_timeout(500)
            assert state()["tracks"][1]["vocal_clips"][0]["color"] == "#7c5cff"

            # Deactivation is a real durable clip state, not only a gray paint job.
            page.mouse.click(arrangement["x"] + 366, arrangement["y"] + 117, button="right")
            page.wait_for_selector(".arrangement-context-menu", timeout=3000)
            page.locator(".arrangement-context-menu button", has_text="Deactivate clip").click()
            page.wait_for_timeout(600)
            assert state()["tracks"][1]["vocal_clips"][0]["disabled"] is True
            page.mouse.click(arrangement["x"] + 366, arrangement["y"] + 117, button="right")
            page.wait_for_selector(".arrangement-context-menu", timeout=3000)
            page.locator(".arrangement-context-menu button", has_text="Activate clip").click()
            page.wait_for_timeout(600)
            assert state()["tracks"][1]["vocal_clips"][0]["disabled"] is False

            # Empty durable boundaries may not overlap either. This is BDF Studio's
            # explicit bounded interpretation because ACE does not document an
            # overlap playback winner for vocal clips.
            page.mouse.dblclick(arrangement["x"] + 76, arrangement["y"] + 41)
            for _ in range(30):
                if len(state()["tracks"][0].get("vocal_clips") or []) == 1:
                    break
                page.wait_for_timeout(100)
            assert len(state()["tracks"][0].get("vocal_clips") or []) == 1
            # A candidate starting just before that clip but extending into it is
            # rejected rather than selecting a nonexistent clip.
            page.mouse.dblclick(arrangement["x"] + 6, arrangement["y"] + 41)
            page.wait_for_timeout(450)
            assert len(state()["tracks"][0].get("vocal_clips") or []) == 1
            assert page.locator(".clip-tool-error", has_text="cannot overlap").count() == 1
            page.mouse.dblclick(arrangement["x"] + 836, arrangement["y"] + 41)
            empty_clips = []
            for _ in range(30):
                empty_clips = sorted(state()["tracks"][0].get("vocal_clips") or [], key=lambda item: item["start_ticks"])
                if len(empty_clips) == 2:
                    break
                page.wait_for_timeout(100)
            assert len(empty_clips) == 2
            first_end = empty_clips[0]["start_ticks"] + empty_clips[0]["duration_ticks"]
            assert first_end <= empty_clips[1]["start_ticks"]
            # The exact right edge is a resize affordance. Probe the visible cursor
            # rather than hard-coding a snap-aligned pixel coordinate, then expanding
            # the empty durable shell into clear space commits through the backend.
            canvas = page.locator(".arrangement-view canvas").first
            resize_x = None
            for offset in range(586, 86, -2):
                candidate = arrangement["x"] + offset
                page.mouse.move(candidate, arrangement["y"] + 38)
                page.wait_for_timeout(8)
                if canvas.evaluate("el => el.style.cursor") == "ew-resize":
                    resize_x = candidate
                    break
            assert resize_x is not None
            before_resize = empty_clips[0]
            page.mouse.down()
            page.mouse.move(resize_x + 80, arrangement["y"] + 38, steps=5)
            page.mouse.up()
            page.wait_for_timeout(700)
            resized_empty = sorted(state()["tracks"][0].get("vocal_clips") or [], key=lambda item: item["start_ticks"])[0]
            assert resized_empty["id"] == before_resize["id"]
            assert resized_empty["duration_ticks"] > before_resize["duration_ticks"]

            # Use the title-strip body rather than the exact left edge; the edge is
            # now reserved for real clip resize.
            page.mouse.move(arrangement["x"] + 936, arrangement["y"] + 38)
            page.mouse.down()
            page.mouse.move(arrangement["x"] + 416, arrangement["y"] + 38, steps=8)
            page.mouse.up()
            page.wait_for_timeout(700)
            after_collision = sorted(state()["tracks"][0].get("vocal_clips") or [], key=lambda item: item["start_ticks"])
            assert len(after_collision) == 2
            first_end = after_collision[0]["start_ticks"] + after_collision[0]["duration_ticks"]
            assert first_end <= after_collision[1]["start_ticks"]

            page.reload(wait_until="networkidle")
            page.wait_for_timeout(650)
            reloaded = state()["tracks"][1]
            assert reloaded["vocal_clips"][0]["id"] == clip["id"]
            assert reloaded["vocal_clips"][0]["color"] == "#7c5cff"
            assert reloaded["notes"][0]["clip_id"] == clip["id"]
            assert not errors, errors[:3]
            browser.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=5)
        except subprocess.TimeoutExpired:
            server.kill()


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_whole_vocal_clip_clipboard_browser_slice(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(tmp_path / "data")
    env["BDF_STUDIO_PORT"] = "8858"
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = "http://127.0.0.1:8858"
    try:
        wait_health(base)
        project = httpx.post(f"{base}/api/projects", json={"title": "Vocal clip clipboard QA"}, headers=loopback_auth_headers()).json()
        track_id = project["tracks"][0]["id"]
        for start in (0, 1680):
            response = httpx.post(f"{base}/api/projects/{project['id']}/tracks/{track_id}/notes", json={"start_ticks": start, "duration_ticks": 480, "pitch": 60, "lyric": "你"}, headers=loopback_auth_headers())
            assert response.status_code == 200, response.text

        def state():
            return httpx.get(f"{base}/api/projects/{project['id']}", headers=loopback_auth_headers()).json()["tracks"][0]

        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            page = browser.new_page(viewport={"width": 1400, "height": 900})
            errors = []
            page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.goto(base, wait_until="networkidle")
            page.locator(f'[data-track-id="{track_id}"] .track-name').click()
            page.wait_for_selector(".arrangement-view canvas", timeout=5000)
            page.wait_for_timeout(500)
            arrangement = page.locator(".arrangement-view canvas").first.bounding_box()
            assert arrangement

            def menu_action(x, name):
                page.mouse.click(arrangement["x"] + x, arrangement["y"] + 41, button="right")
                page.wait_for_timeout(150)
                page.locator(".arrangement-context-menu button", has_text=name).click()
                page.wait_for_timeout(450)

            menu_action(36, "Copy vocal clip")
            menu_action(586, "Paste copied part at cursor")
            saved = state()
            for _ in range(30):
                saved = state()
                if len(saved.get("vocal_clips") or []) == 3 and len(saved["notes"]) == 3:
                    break
                page.wait_for_timeout(100)
            assert len(saved.get("vocal_clips") or []) == 3
            assert len(saved["notes"]) == 3
            pasted = next(clip for clip in saved["vocal_clips"] if clip["start_ticks"] == 2520)
            assert pasted["id"].startswith("vocalclip_")
            assert any(note["clip_id"] == pasted["id"] and note["start_ticks"] == 2520 for note in saved["notes"])

            menu_action(601, "Duplicate vocal clip")
            for _ in range(30):
                saved = state()
                if len(saved.get("vocal_clips") or []) == 4:
                    break
                page.wait_for_timeout(100)
            assert len(saved.get("vocal_clips") or []) == 4
            assert any(clip["start_ticks"] == 3000 for clip in saved["vocal_clips"])

            menu_action(706, "Delete vocal clip")
            for _ in range(30):
                saved = state()
                if len(saved.get("vocal_clips") or []) == 3 and len(saved["notes"]) == 3:
                    break
                page.wait_for_timeout(100)
            assert len(saved.get("vocal_clips") or []) == 3
            assert len(saved["notes"]) == 3
            page.keyboard.press("Control+z")
            for _ in range(30):
                saved = state()
                if len(saved.get("vocal_clips") or []) == 4 and len(saved["notes"]) == 4:
                    break
                page.wait_for_timeout(100)
            assert len(saved.get("vocal_clips") or []) == 4
            assert len(saved["notes"]) == 4

            menu_action(36, "Paste copied part at cursor")
            page.wait_for_timeout(250)
            assert "overlap" in (page.locator(".clip-tool-error").text_content() or "").lower()
            assert len(state().get("vocal_clips") or []) == 4

            page.reload(wait_until="networkidle")
            page.wait_for_timeout(700)
            reloaded = state()
            assert len(reloaded.get("vocal_clips") or []) == 4
            assert len(reloaded["notes"]) == 4
            unexpected_errors = [error for error in errors if "status of 422" not in error]
            assert not unexpected_errors, unexpected_errors[:3]
            browser.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=5)
        except subprocess.TimeoutExpired:
            server.kill()
