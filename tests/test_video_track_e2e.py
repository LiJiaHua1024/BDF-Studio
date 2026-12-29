import base64
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from bdf_studio.core.models import Project, Track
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


def wait_project_state(base: str, project_id: str, predicate, timeout=8.0):
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        try:
            last = httpx.get(f"{base}/api/projects/{project_id}", timeout=1.0, headers=loopback_auth_headers()).json()
            if predicate(last):
                return last
        except Exception:
            pass
        time.sleep(0.08)
    raise AssertionError(f"project state condition was not met; last={last}")


def fixture_video(path: Path, duration=1.4, frequency=440):
    video_args = ["-c:v", "libvpx", "-pix_fmt", "yuv420p", "-c:a", "libopus"] if path.suffix.lower() == ".webm" else ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac"]
    subprocess.run([
        "ffmpeg", "-y", "-v", "error",
        "-f", "lavfi", "-i", f"testsrc2=size=320x180:rate=12:duration={duration}",
        "-f", "lavfi", "-i", f"sine=frequency={frequency}:sample_rate=44100:duration={duration}",
        "-shortest", *video_args, str(path),
    ], check=True, capture_output=True)
    return path


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_video_track_browser_vertical_slice(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    data = tmp_path / "data"
    project = Project(title="Video E2E")
    project.add_track(Track(name="Vocal 1"))
    ProjectStore(data / "projects").save(project)
    source = fixture_video(tmp_path / "score-video.webm", frequency=440)
    replacement = fixture_video(tmp_path / "replacement-video.webm", duration=1.0, frequency=660)

    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(data)
    env["BDF_STUDIO_PORT"] = "8931"
    artifacts = ROOT / "artifacts" / "e2e_screenshots" / "video_track_e2e"
    artifacts.mkdir(parents=True, exist_ok=True)
    server_stdout = open(artifacts / "server.stdout.log", "w")
    server_stderr = open(artifacts / "server.stderr.log", "w")
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=server_stdout, stderr=server_stderr)
    base = "http://127.0.0.1:8931"
    try:
        wait_health(base)
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--autoplay-policy=no-user-gesture-required", "--mute-audio"])
            page = browser.new_page(viewport={"width": 1500, "height": 900})
            errors = []
            failed_requests = []
            page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
            page.on("requestfailed", lambda request: failed_requests.append(request.url) if "ERR_ABORTED" not in str(request.failure or "").upper() else None)
            page.goto(f"{base}/?videoqa={time.time()}", wait_until="networkidle")
            if page.locator(".video-lane").count() == 0:
                page.get_by_label("Dock Video Track", exact=True).click()
            page.wait_for_selector(".video-lane", timeout=5000)

            # Hide/show is a real global-track visibility control.
            page.get_by_label("Dock Video Track", exact=True).click()
            page.wait_for_timeout(120)
            assert page.locator(".video-lane").count() == 0
            page.get_by_label("Dock Video Track", exact=True).click()
            page.wait_for_selector(".video-lane")

            # Regression: a just-scheduled visibility autosave must not erase the import.
            page.get_by_label("Dock Video Track", exact=True).click()
            page.get_by_label("Dock Video Track", exact=True).click()
            video_payload = base64.b64encode(source.read_bytes()).decode()
            page.evaluate(
                """({ payload, name }) => {
                  const bytes = Uint8Array.from(atob(payload), char => char.charCodeAt(0))
                  const file = new File([bytes], name, { type: 'video/webm' })
                  const transfer = new DataTransfer()
                  transfer.items.add(file)
                  const lane = document.querySelector('.video-lane')
                  const rect = lane.getBoundingClientRect()
                  const init = { bubbles: true, cancelable: true, dataTransfer: transfer, clientX: rect.left + 212, clientY: rect.top + 30 }
                  lane.dispatchEvent(new DragEvent('dragover', init))
                  lane.dispatchEvent(new DragEvent('drop', init))
                }""",
                {"payload": video_payload, "name": source.name},
            )
            imported_project = wait_project_state(base, project.id, lambda p: bool(p["video_track"].get("clip")))
            assert imported_project["video_track"]["clip"]["start_ticks"] > 0
            page.wait_for_timeout(900)
            saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
            clip = saved["video_track"]["clip"]
            assert clip is not None, "stale autosave erased the imported video clip"
            assert clip["width"] == 320 and clip["height"] == 180 and clip["has_audio"] is True
            assert clip["duration_ticks"] > 0

            # Monitor opens automatically, is non-modal, and visually follows the transport.
            page.wait_for_selector(".video-monitor video", timeout=5000)
            assert page.locator(".video-monitor-backdrop").count() == 0
            page.evaluate(
                """() => {
                  window.__videoStarts = []
                  window.__originalBufferStart ||= AudioBufferSourceNode.prototype.start
                  const original = window.__originalBufferStart
                  AudioBufferSourceNode.prototype.start = function(when = 0, offset = 0, duration) {
                    window.__videoStarts.push({ when, offset, duration, bufferDuration: this.buffer?.duration || 0, now: this.context.currentTime })
                    return original.call(this, when, offset, duration)
                  }
                }"""
            )
            page.locator(".play-button").click()
            page.wait_for_timeout(850)
            monitor_state = page.evaluate(
                """() => {
                  const video = document.querySelector('.video-monitor video')
                  return { currentTime: video?.currentTime ?? -1, paused: video?.paused ?? true, muted: video?.muted ?? false, width: video?.videoWidth || 0 }
                }"""
            )
            assert monitor_state["width"] == 320
            assert monitor_state["paused"] is False
            assert monitor_state["currentTime"] > 0.05
            assert monitor_state["muted"] is True  # transport graph owns audio; monitor must not double it
            starts = page.evaluate("() => window.__videoStarts")
            video_starts = [item for item in starts if abs(item["bufferDuration"] - clip["duration_seconds"]) < 0.2]
            assert len(video_starts) == 1, f"embedded video audio should schedule exactly once, got {starts}"
            page.locator(".play-button").click()
            page.wait_for_timeout(250)

            # Lane dragging moves the clip musically and Undo restores it.
            before_start = clip["start_ticks"]
            box = page.locator(".video-lane canvas").bounding_box()
            assert box
            # Clip begins at the current playhead import position (initially zero).
            ppq = project.ppq
            px_per_beat = 112  # initial TimelineState used by a fresh browser profile
            clip_left = box["x"] + 196 + (before_start / ppq) * px_per_beat
            clip_width = max(8, (clip["duration_ticks"] / ppq) * px_per_beat)
            y = box["y"] + 31
            x = clip_left + min(90, clip_width / 2)
            page.mouse.move(x, y)
            page.mouse.down()
            page.mouse.move(x + 112, y, steps=10)
            page.mouse.up()
            moved_project = wait_project_state(
                base, project.id,
                lambda payload: (payload["video_track"].get("clip") or {}).get("start_ticks", 0) > before_start + 300,
                timeout=2.5,
            )
            moved = moved_project["video_track"]["clip"]
            assert moved["start_ticks"] > before_start + 300
            page.keyboard.press("Control+z")
            page.wait_for_timeout(650)
            undone = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()["video_track"]["clip"]
            assert undone["start_ticks"] == before_start

            # Numeric gain/fades are real editable state and survive reload.
            page.locator("input[aria-label='Video clip gain']").fill("-4")
            page.locator("input[aria-label='Video clip gain']").press("Enter")
            page.locator("input[aria-label='Video fade in ticks']").fill("120")
            page.locator("input[aria-label='Video fade in ticks']").press("Enter")
            page.locator("input[aria-label='Video fade out ticks']").fill("240")
            page.locator("input[aria-label='Video fade out ticks']").press("Enter")
            page.wait_for_timeout(750)
            page.reload(wait_until="networkidle")
            page.wait_for_selector(".video-lane")
            reloaded = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()["video_track"]["clip"]
            assert reloaded["gain_db"] == -4
            assert reloaded["fade_in_ticks"] == 120
            assert reloaded["fade_out_ticks"] == 240

            # Mixer strip mirrors global video state and remains operable.
            page.locator(".mixer-toggle").click()
            page.wait_for_selector("[aria-label='Video mixer strip']")
            assert page.locator("[aria-label='Video mixer strip'] input[aria-label='Video volume']").input_value() == "0.8"
            page.locator("[aria-label='Video mixer strip'] input[aria-label='Video volume']").fill("0.45")
            page.locator("[aria-label='Video mixer strip'] button", has_text="M").click()
            page.wait_for_timeout(650)
            state = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()["video_track"]
            assert state["volume"] == 0.45 and state["mute"] is True
            assert page.locator(".video-lane-controls .toggle.active").first.count() == 1
            page.locator("[aria-label='Video mixer strip'] button", has_text="M").click()
            page.wait_for_timeout(450)

            # Replacement preserves the documented BDF Studio timing/edit interpretation.
            original_duration = reloaded["duration_ticks"]
            page.locator(".video-lane input[type=file]").nth(1).set_input_files(str(replacement))
            wait_project_state(base, project.id, lambda p: (p["video_track"].get("clip") or {}).get("label") == "replacement-video")
            replaced = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()["video_track"]["clip"]
            assert replaced["start_ticks"] == reloaded["start_ticks"]
            assert replaced["duration_ticks"] == original_duration
            assert replaced["fade_in_ticks"] == 120 and replaced["fade_out_ticks"] == 240 and replaced["gain_db"] == -4
            assert replaced["path"] != reloaded["path"]

            # Detach creates an aligned real audio clip and disables embedded-audio scheduling.
            page.locator(".video-clip-controls button", has_text="Detach").click()
            wait_project_state(base, project.id, lambda p: bool(
                (p["video_track"].get("clip") or {}).get("audio_detached")
                and any(item.get("id") == (p["video_track"].get("clip") or {}).get("detached_clip_id") for track in p["tracks"] for item in track.get("clips", []))
            ))
            detached_project = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
            video_clip = detached_project["video_track"]["clip"]
            detached_id = video_clip["detached_clip_id"]
            audio_clip = next(item for track in detached_project["tracks"] for item in track.get("clips", []) if item["id"] == detached_id)
            assert audio_clip["start_ticks"] == video_clip["start_ticks"]
            assert audio_clip["duration_ticks"] == video_clip["duration_ticks"]
            assert audio_clip["fade_in_ticks"] == 120 and audio_clip["fade_out_ticks"] == 240
            assert audio_clip["gain_db"] == -4
            page.locator(".video-clip-controls button", has_text="Detach").wait_for(state="detached", timeout=5000)
            page.locator(".video-clip-controls button", has_text="Reattach").click()
            wait_project_state(base, project.id, lambda p: not (p["video_track"].get("clip") or {}).get("audio_detached"))
            reattached_project = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
            assert reattached_project["video_track"]["clip"]["detached_clip_id"] is None
            assert not any(item.get("id") == detached_id for track in reattached_project["tracks"] for item in track.get("clips", []))
            page.locator(".video-clip-controls button", has_text="Detach").wait_for(state="visible", timeout=5000)

            # Double-clicking the lane clip reopens the monitor after reload.
            box = page.locator(".video-lane canvas").bounding_box()
            assert box
            page.mouse.dblclick(box["x"] + 252, box["y"] + 31)
            page.wait_for_selector(".video-monitor video", timeout=4000)

            # Narrow layout remains usable; capture evidence and console/network health.
            page.set_viewport_size({"width": 1272, "height": 820})
            page.wait_for_timeout(350)
            layout = page.evaluate(
                """() => ({
                  bodyWidth: document.body.scrollWidth,
                  innerWidth,
                  laneVisible: Boolean(document.querySelector('.video-lane')),
                  stripVisible: Boolean(document.querySelector('[aria-label="Video mixer strip"]')),
                  monitorWidth: document.querySelector('.video-monitor')?.getBoundingClientRect().width || 0
                })"""
            )
            assert layout["laneVisible"] and layout["stripVisible"]
            assert layout["monitorWidth"] > 250
            page.screenshot(path=str(artifacts / "video-track-narrow.png"), full_page=True)
            page.set_viewport_size({"width": 1500, "height": 900})
            page.wait_for_timeout(200)
            page.screenshot(path=str(artifacts / "video-track-wide.png"), full_page=True)
            (artifacts / "results.json").write_text(json.dumps({
                "clip": video_clip,
                "detached_clip": audio_clip,
                "monitor_state": monitor_state,
                "audio_source_starts": video_starts,
                "layout": layout,
                "console_errors": errors,
                "failed_requests": failed_requests,
            }, indent=2))
            assert not [item for item in errors if "favicon" not in item.lower()]
            assert not [url for url in failed_requests if "/api/events" not in url]
            browser.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=4)
        except subprocess.TimeoutExpired:
            server.kill()
