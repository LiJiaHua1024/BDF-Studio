import json
import os
import subprocess
import sys
import time
from pathlib import Path

import httpx
import numpy as np
import pytest

from bdf_studio.core.audio import write_wav
from bdf_studio.core.models import AudioClip, Note, Project, Track, TrackType
from bdf_studio.core.project_store import ProjectStore
from bdf_studio.core.video import import_video_clip
from tests.browser_utils import default_browser_executable, loopback_auth_headers, open_studio_tab
from tests.test_video_track import make_fixture_video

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


def wait_for(predicate, timeout=10.0, interval=0.12, message="condition timed out"):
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


def wait_project_state(base: str, project_id: str, predicate, timeout=8.0):
    return wait_for(
        lambda: (lambda payload: payload if predicate(payload) else None)(httpx.get(f"{base}/api/projects/{project_id}", timeout=1.0, headers=loopback_auth_headers()).json()),
        timeout=timeout,
        message="project state condition was not met",
    )


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_m44_video_transforms_and_dynamic_lyrics_browser_slice(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    data = tmp_path / "data"
    uploads = data / "uploads"
    project = Project(title="M4.4 Browser QA")
    vocal = Track(name="Lead", type=TrackType.VOCAL)
    vocal.add_note(Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="你"))
    vocal.add_note(Note(start_ticks=480, duration_ticks=480, pitch=62, lyric="好"))
    project.add_track(vocal)
    sr = 24000
    t = np.arange(sr * 2, dtype=np.float32) / sr
    bed_path = tmp_path / "bed.wav"
    write_wav(bed_path, 0.28 * np.sin(2 * np.pi * 330 * t), sr)
    bed = Track(name="Bed", type=TrackType.ACCOMPANIMENT)
    bed.clips.append(AudioClip(path=str(bed_path), start_ticks=0, duration_ticks=project.seconds_to_ticks(2.0), label="Bed"))
    project.add_track(bed)
    fixture = make_fixture_video(tmp_path / "m44-video.mp4", duration=1.4)
    import_video_clip(project, fixture, uploads, 0)
    ProjectStore(data / "projects").save(project)

    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(data)
    env["BDF_STUDIO_PORT"] = "8944"
    artifacts = ROOT / "artifacts" / "e2e_screenshots" / "m44_video_lyrics"
    artifacts.mkdir(parents=True, exist_ok=True)
    server_stdout = open(artifacts / "server.stdout.log", "w")
    server_stderr = open(artifacts / "server.stderr.log", "w")
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=server_stdout, stderr=server_stderr)
    base = "http://127.0.0.1:8944"
    try:
        wait_health(base)
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--autoplay-policy=no-user-gesture-required", "--mute-audio"])
            try:
                page = browser.new_page(viewport={"width": 1500, "height": 900})
                errors = []
                failed = []
                page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
                page.on("response", lambda response: failed.append(f"{response.status} {response.url}") if response.status >= 400 else None)
                # English labels, whatever language this machine prefers; the zh pass below asks by query.
                page.add_init_script("localStorage.setItem('bdf_studio_ui_locale', 'en')")
                page.goto(f"{base}/?qa=m44-{time.time()}", wait_until="networkidle")
                page.wait_for_selector(".video-lane", timeout=6000)

                lane_box = page.locator(".video-lane canvas").bounding_box()
                assert lane_box
                # The track header covers the left end of the canvas, so aim just past it, on the clip.
                header_box = page.locator(".video-lane-controls").bounding_box()
                assert header_box
                page.mouse.dblclick(header_box["x"] + header_box["width"] + 60, lane_box["y"] + 30)
                page.wait_for_selector(".video-monitor .video-canvas-preview video", timeout=5000)
                # The picture transform is open by default inside the monitor.
                lane_picture = page.locator(".video-monitor .video-picture-controls")
                lane_picture.locator("input[aria-label='Video picture scale']").fill("1.4")
                # Offsets are typed in picture pixels; the 160x90 fixture stores them as 0.25 and -0.1.
                lane_picture.locator("input[aria-label='Video picture offset X']").fill("40")
                lane_picture.locator("input[aria-label='Video picture offset Y']").fill("-9")
                lane_picture.locator("input[aria-label='Video visual fade in milliseconds']").fill("700")
                lane_picture.locator("input[aria-label='Video visual fade out milliseconds']").fill("0")
                saved = wait_project_state(
                    base,
                    project.id,
                    lambda payload: (lambda clip: clip is not None and abs(clip.get("scale", 0) - 1.4) < 1e-6 and abs(clip.get("offset_x", 0) - 0.25) < 1e-6 and clip.get("fade_in_ms") == 700)(payload["video_track"].get("clip")),
                )
                clip = saved["video_track"]["clip"]
                assert clip["offset_y"] == pytest.approx(-0.1)

                translate = page.locator(".video-transform-frame").evaluate("el => el.style.transform")
                scale = page.locator(".video-transform-scale").evaluate("el => el.style.transform")
                assert "translate(25%, -10%)" in translate
                assert "scale(1.4)" in scale

                page.locator(".play-button").first.click()
                page.wait_for_timeout(120)
                alpha_early = float(page.locator(".video-transform-frame").evaluate("el => getComputedStyle(el).opacity"))
                page.wait_for_timeout(300)
                alpha_later = float(page.locator(".video-transform-frame").evaluate("el => getComputedStyle(el).opacity"))
                page.locator(".play-button").first.click()
                assert 0 <= alpha_early < 0.85
                assert alpha_later > alpha_early + 0.08

                lane_picture.locator("input[aria-label='Video visual fade out milliseconds']").fill("120")
                wait_project_state(base, project.id, lambda payload: (payload["video_track"].get("clip") or {}).get("fade_out_ms") == 120)
                undo = page.locator("button[aria-label='Undo']").first
                redo = page.locator("button[aria-label='Redo']").first
                wait_for(lambda: undo.is_enabled(), message="undo button never became enabled")
                undo.click()
                wait_project_state(base, project.id, lambda payload: (payload["video_track"].get("clip") or {}).get("fade_out_ms") == 0)
                wait_for(lambda: redo.is_enabled(), message="redo button never became enabled")
                redo.click()
                wait_project_state(base, project.id, lambda payload: (payload["video_track"].get("clip") or {}).get("fade_out_ms") == 120)
                page.reload(wait_until="networkidle")
                page.wait_for_selector(".video-lane", timeout=5000)
                reloaded = httpx.get(f"{base}/api/projects/{project.id}", timeout=2, headers=loopback_auth_headers()).json()["video_track"]["clip"]
                assert reloaded["scale"] == pytest.approx(1.4)
                assert reloaded["offset_x"] == pytest.approx(0.25)
                assert reloaded["offset_y"] == pytest.approx(-0.1)
                assert reloaded["fade_in_ms"] == 700
                assert reloaded["fade_out_ms"] == 120

                open_studio_tab(page, "export")
                page.wait_for_selector(".mv-panel .mv-preview canvas", timeout=5000)
                archetypes = page.locator(".mv-archetypes button")
                assert archetypes.count() >= 6
                page.locator(".mv-archetypes button[aria-pressed='false']").first.click()
                saved_mv = wait_project_state(
                    base,
                    project.id,
                    lambda payload: (payload.get("metadata") or {}).get("mv", {}).get("archetype") not in (None, "cover_lyrics"),
                )
                style = saved_mv["metadata"]["mv"]
                assert "karaoke_style" not in saved_mv["metadata"]
                page.screenshot(path=str(artifacts / "m44-export-mv.png"), full_page=True)

                page.set_viewport_size({"width": 1100, "height": 780})
                page.goto(f"{base}/?qa=m44-zh-{time.time()}&lang=zh-CN", wait_until="networkidle")
                export_trigger = page.get_by_label("导出", exact=True).first
                if export_trigger.count():
                    export_trigger.click(timeout=5000)
                else:
                    open_studio_tab(page, "export")
                page.wait_for_selector(".mv-panel", timeout=5000)
                page.wait_for_timeout(500)
                layout = page.evaluate(
                    """() => ({
                      innerWidth,
                      bodyWidth: document.body.scrollWidth,
                      documentWidth: document.documentElement.scrollWidth,
                      archetypeButtons: document.querySelectorAll('.mv-archetypes button').length,
                      previewVisible: Boolean(document.querySelector('.mv-panel .mv-preview canvas'))
                    })"""
                )
                assert layout["archetypeButtons"] >= 6 and layout["previewVisible"]
                assert layout["bodyWidth"] <= layout["innerWidth"] + 2, layout
                page.screenshot(path=str(artifacts / "m44-zh-narrow.png"), full_page=True)

                unexpected = [item for item in errors if "favicon" not in item.lower()]
                assert not unexpected, f"console errors: {unexpected[:4]}"
                assert not failed, f"failed responses: {failed[:4]}"
                (artifacts / "results.json").write_text(json.dumps({
                    "clip": reloaded,
                    "mv_scene": style,
                    "layout": layout,
                    "alpha": {"early": alpha_early, "later": alpha_later},
                }, indent=2, ensure_ascii=False))
            finally:
                browser.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=8)
        except subprocess.TimeoutExpired:
            server.kill()
