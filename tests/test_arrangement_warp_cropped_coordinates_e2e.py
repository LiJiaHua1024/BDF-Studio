import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import numpy as np
import pytest
import soundfile as sf

from bdf_studio.core.audio_editing import set_clip_warp_enabled
from bdf_studio.core.models import AudioClip, Project, Track, TrackType, WarpMarker
from bdf_studio.core.project_store import ProjectStore
from tests.browser_utils import default_browser_executable, loopback_auth_headers

ROOT = Path(__file__).resolve().parent.parent
ARTIFACTS = ROOT / "artifacts" / "e2e_screenshots" / "warp_cropped_coordinates_qa"


def unused_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def wait_health(base: str):
    deadline = time.time() + 10
    while time.time() < deadline:
        try:
            if httpx.get(f"{base}/api/health", timeout=0.5, headers=loopback_auth_headers()).status_code == 200:
                return
        except Exception:
            time.sleep(0.1)
    raise RuntimeError("server did not start")


def project_clip(base: str, project_id: str) -> dict:
    payload = httpx.get(f"{base}/api/projects/{project_id}", timeout=4, headers=loopback_auth_headers()).json()
    return payload["tracks"][0]["clips"][0]


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
@pytest.mark.parametrize("insertion_method", ["doubleclick", "contextmenu"])
def test_cropped_unwarped_clip_insertion_uses_clicked_warp_position(tmp_path, insertion_method):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    data = tmp_path / "data"
    data.mkdir(parents=True)
    sr = 24000
    t = np.arange(sr * 2) / sr
    # Make the two halves visibly and audibly distinct. Only the second half is
    # exposed by the arrangement clip crop.
    audio = (0.18 * np.sin(2 * np.pi * (220 + 110 * (t >= 1.0)) * t)).astype(np.float32)
    wav = data / "uploads" / "cropped-warp-source.wav"
    wav.parent.mkdir(parents=True, exist_ok=True)
    sf.write(wav, audio, sr)

    project = Project(title="Warp cropped coordinate QA")
    track = project.add_track(Track(name="Cropped Audio", type=TrackType.AUDIO, color="#e5a44f"))
    # At the default 120 BPM, 960 ticks are exactly one second. The clip exposes
    # source range 1s..2s while the full 2s media remains visible in the editor.
    track.clips.append(AudioClip(path=str(wav), start_ticks=0, offset_ticks=960, duration_ticks=960, label="cropped", beat_times=[1.5], downbeat_times=[1.5]))
    store = ProjectStore(data / "projects")
    store.save(project)

    port = unused_port()
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(data)
    env["BDF_STUDIO_PORT"] = str(port)
    env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = f"http://127.0.0.1:{port}"
    try:
        wait_health(base)
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            page = browser.new_page(viewport={"width": 1400, "height": 900})
            errors = []
            page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
            page.goto(base + "/?qa=warp-cropped-coordinates", wait_until="networkidle")
            page.wait_for_selector(".arrangement-view canvas", timeout=8000)
            page.wait_for_timeout(600)

            arrangement = page.locator(".arrangement-view canvas")
            box = arrangement.bounding_box()
            assert box
            page.mouse.dblclick(box["x"] + 100, box["y"] + 24 + 31)
            page.wait_for_selector(".audio-clip-editor", timeout=6000)

            warp_card = page.locator(".v2-audio-warp-card")
            on_button = warp_card.locator(".bdf-segmented-item").nth(1)
            assert (on_button.text_content() or "").strip().upper() == "ON"
            on_button.click()
            page.wait_for_timeout(500)
            enabled_clip = project_clip(base, project.id)
            assert enabled_clip["warp_active"] is True
            assert enabled_clip["path"] == str(wav), "identity warp enable should still reference the unwarped source before the first edit"
            assert enabled_clip["offset_ticks"] == 960

            waveform = page.locator(".v2-audio-waveform")
            waveform_box = waveform.bounding_box()
            assert waveform_box
            marker_lefts = page.locator(".warp-marker").evaluate_all("els => els.map(el => parseFloat(el.style.left))")
            assert len(marker_lefts) >= 2
            assert abs(marker_lefts[0] - 50) < 1.5, f"unwarped cropped start marker must be shown at the trim start, got {marker_lefts}"
            assert abs(marker_lefts[-1] - 100) < 1.5, f"unwarped cropped end marker must be shown at the trim end, got {marker_lefts}"
            suggestion_lefts = page.locator(".warp-beat-suggestion").evaluate_all("els => els.map(el => parseFloat(el.style.left))")
            assert len(suggestion_lefts) == 1
            assert abs(suggestion_lefts[0] - 75) < 1.5, f"analyzed beat suggestion at cropped input 0.5s must be shown at source 1.5s, got {suggestion_lefts}"
            initial_outside_left = page.locator(".clip-editor-outside-left").evaluate("el => parseFloat(el.style.width)")
            assert abs(initial_outside_left - 50) < 0.05

            # Zoom around the visible crop midpoint with the documented Ctrl+wheel
            # gesture. Because that point is the zoom anchor, the same 75% screen
            # position still means source time 1.5s after zooming; this makes the
            # assertion sensitive to coordinate conversion rather than zoom=1 luck.
            anchor_x = waveform_box["x"] + waveform_box["width"] * 0.75
            anchor_y = waveform_box["y"] + waveform_box["height"] * 0.55
            page.mouse.move(anchor_x, anchor_y)
            page.keyboard.down("Control")
            page.mouse.wheel(0, -240)
            page.keyboard.up("Control")
            page.wait_for_timeout(180)
            zoomed_outside_left = page.locator(".clip-editor-outside-left").evaluate("el => el.style.width")
            assert zoomed_outside_left != initial_outside_left, "Ctrl+wheel must zoom the cropped waveform editor before the insertion probe"

            waveform_box = waveform.bounding_box()
            assert waveform_box
            click_x = waveform_box["x"] + waveform_box["width"] * 0.75
            click_y = waveform_box["y"] + waveform_box["height"] * 0.55
            if insertion_method == "doubleclick":
                page.mouse.dblclick(click_x, click_y)
            else:
                page.mouse.click(click_x, click_y, button="right")
                page.wait_for_selector(".warp-context-menu", timeout=3000)
                page.locator(".warp-context-menu button").first.click()

            deadline = time.time() + 7
            markers = []
            while time.time() < deadline:
                clip = project_clip(base, project.id)
                markers = clip.get("warp_markers") or []
                if any(0.45 <= float(item.get("source_seconds", -1)) <= 0.55 and 0.45 <= float(item.get("target_seconds", -1)) <= 0.55 for item in markers):
                    break
                if clip.get("path") != str(wav) and len(markers) >= 3:
                    # The render has finished; continuing to wait cannot repair a
                    # marker inserted in the wrong coordinate domain.
                    break
                page.wait_for_timeout(180)
            assert any(
                0.45 <= float(item.get("source_seconds", -1)) <= 0.55 and 0.45 <= float(item.get("target_seconds", -1)) <= 0.55
                for item in markers
            ), f"double-clicking the visible crop midpoint must create an active interior marker near 0.5s; persisted markers: {markers}"

            clip = project_clip(base, project.id)
            assert clip["warp_active"] is True
            assert clip["path"] != str(wav), "a non-identity marker insertion must render a truthful warp proxy"
            ARTIFACTS.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(ARTIFACTS / "01_cropped_warp_coordinate.png"), full_page=True)
            serious = [error for error in errors if "/api/events" not in error and "favicon" not in error]
            assert serious == []
            browser.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=5)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait(timeout=5)

@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_cropped_unwarped_identity_marker_drag_and_ctrl_bypass_browser(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    data = tmp_path / "data"
    data.mkdir(parents=True)
    sr = 24000
    t = np.arange(sr * 2) / sr
    audio = (0.18 * np.sin(2 * np.pi * 330 * t)).astype(np.float32)
    wav = data / "uploads" / "cropped-warp-drag-source.wav"
    wav.parent.mkdir(parents=True, exist_ok=True)
    sf.write(wav, audio, sr)

    project = Project(title="Warp cropped drag QA")
    track = project.add_track(Track(name="Cropped Drag Audio", type=TrackType.AUDIO, color="#e5a44f"))
    identity_markers = [
        WarpMarker(source_seconds=0.0, target_seconds=0.0),
        WarpMarker(source_seconds=0.5, target_seconds=0.5),
        WarpMarker(source_seconds=1.0, target_seconds=1.0),
    ]
    track.clips.append(AudioClip(path=str(wav), start_ticks=0, offset_ticks=960, duration_ticks=960, label="cropped-drag", warp_markers=identity_markers))
    store = ProjectStore(data / "projects")
    store.save(project)

    port = unused_port()
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(data)
    env["BDF_STUDIO_PORT"] = str(port)
    env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = f"http://127.0.0.1:{port}"
    try:
        wait_health(base)
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            page = browser.new_page(viewport={"width": 1400, "height": 900})
            errors = []
            page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
            page.goto(base + "/?qa=warp-cropped-drag", wait_until="networkidle")
            page.wait_for_selector(".arrangement-view canvas", timeout=8000)
            page.wait_for_timeout(600)

            arrangement = page.locator(".arrangement-view canvas")
            box = arrangement.bounding_box()
            assert box
            page.mouse.dblclick(box["x"] + 100, box["y"] + 24 + 31)
            page.wait_for_selector(".audio-clip-editor", timeout=6000)
            warp_card = page.locator(".v2-audio-warp-card")
            warp_card.locator(".bdf-segmented-item").nth(1).click()
            page.wait_for_timeout(500)
            enabled_clip = project_clip(base, project.id)
            assert enabled_clip["warp_active"] is True
            assert enabled_clip["path"] == str(wav), "an all-identity marker chain must enable without rendering a proxy"

            waveform = page.locator(".v2-audio-waveform")
            waveform_box = waveform.bounding_box()
            assert waveform_box
            marker_lefts = page.locator(".warp-marker").evaluate_all("els => els.map(el => parseFloat(el.style.left))")
            assert len(marker_lefts) == 3
            assert abs(marker_lefts[1] - 75) < 1.5, f"identity interior marker must be visible at the cropped source midpoint, got {marker_lefts}"

            interior = page.locator(".warp-marker").nth(1)
            marker_box = interior.bounding_box()
            assert marker_box
            start_x = marker_box["x"] + marker_box["width"] / 2
            start_y = marker_box["y"] + marker_box["height"] / 2
            # Move 10% of the full 2s editor width left: exactly 0.2s under the
            # Ctrl/⌘ temporary snap bypass, independent of the musical grid.
            end_x = start_x - waveform_box["width"] * 0.10
            page.mouse.move(start_x, start_y)
            page.mouse.down()
            page.keyboard.down("Control")
            page.mouse.move(end_x, start_y, steps=6)
            page.mouse.up()
            page.keyboard.up("Control")

            deadline = time.time() + 8
            dragged = None
            markers = []
            while time.time() < deadline:
                clip = project_clip(base, project.id)
                markers = clip.get("warp_markers") or []
                dragged = next((item for item in markers if abs(float(item.get("source_seconds", -1)) - 0.5) < 0.001), None)
                if dragged and abs(float(dragged.get("target_seconds", -1)) - 0.3) < 0.04:
                    break
                if clip.get("path") != str(wav) and dragged:
                    break
                page.wait_for_timeout(180)
            assert dragged is not None, f"interior identity marker missing after drag; markers: {markers}"
            assert abs(float(dragged.get("target_seconds", -1)) - 0.3) < 0.04, (
                "Ctrl bypass drag from the corrected cropped-editor position must move the interior target "
                f"from 0.5s to about 0.3s; markers: {markers}"
            )
            clip = project_clip(base, project.id)
            assert clip["path"] != str(wav), "the non-identity drag must render a truthful warp proxy"
            serious = [error for error in errors if "/api/events" not in error and "favicon" not in error]
            assert serious == []
            browser.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=5)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait(timeout=5)


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_unwarped_active_warp_end_trim_is_bounded_by_output_graph_browser(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    data = tmp_path / "data"
    data.mkdir(parents=True)
    sr = 24000
    t = np.arange(sr * 5) / sr
    audio = (0.16 * np.sin(2 * np.pi * 260 * t)).astype(np.float32)
    wav = data / "uploads" / "warp-end-trim-source.wav"
    wav.parent.mkdir(parents=True, exist_ok=True)
    sf.write(wav, audio, sr)

    project = Project(title="Warp end trim bounds QA")
    track = project.add_track(Track(name="Interior Cropped Audio", type=TrackType.AUDIO, color="#e5a44f"))
    # The unwarped input is only source 1s..2s inside a 5s file. At 120 BPM
    # 960 ticks are one second, so a correct active-warp output crop is 960 ticks.
    track.clips.append(AudioClip(path=str(wav), start_ticks=0, offset_ticks=960, duration_ticks=960, label="interior-crop"))
    store = ProjectStore(data / "projects")
    store.save(project)

    port = unused_port()
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(data)
    env["BDF_STUDIO_PORT"] = str(port)
    env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = f"http://127.0.0.1:{port}"
    try:
        wait_health(base)
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            page = browser.new_page(viewport={"width": 1400, "height": 900})
            errors = []
            page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
            page.goto(base + "/?qa=warp-end-trim-bounds", wait_until="networkidle")
            page.wait_for_selector(".arrangement-view canvas", timeout=8000)
            page.wait_for_timeout(600)

            arrangement = page.locator(".arrangement-view canvas")
            box = arrangement.bounding_box()
            assert box
            page.mouse.dblclick(box["x"] + 100, box["y"] + 24 + 31)
            page.wait_for_selector(".audio-clip-editor", timeout=6000)
            warp_card = page.locator(".v2-audio-warp-card")
            warp_card.locator(".bdf-segmented-item").nth(1).click()
            page.wait_for_timeout(500)
            enabled_clip = project_clip(base, project.id)
            assert enabled_clip["warp_active"] is True
            assert enabled_clip["path"] == str(wav)
            assert enabled_clip["duration_ticks"] == 960
            page.wait_for_selector(".v2-audio-wave-svg", timeout=6000)

            end_flag = page.locator(".clip-trim-end")
            flag_box = end_flag.bounding_box()
            ruler_box = page.locator(".audio-clip-ruler").bounding_box()
            assert flag_box and ruler_box
            # The visible input end starts at source 2s (40% of the 5s editor).
            # Drag far toward source 4s (80%). A correct warp output crop must clamp
            # at the unwarped input/output-graph end instead of following the file.
            start_x = flag_box["x"] + flag_box["width"] / 2
            start_y = flag_box["y"] + flag_box["height"] / 2
            end_x = ruler_box["x"] + ruler_box["width"] * 0.80
            page.mouse.move(start_x, start_y)
            page.mouse.down()
            page.mouse.move(end_x, start_y, steps=7)
            page.mouse.up()
            page.wait_for_timeout(850)

            clip = project_clip(base, project.id)
            assert clip["duration_ticks"] == 960, (
                "unwarped active-warp end trim must remain bounded by the 1s output graph; "
                f"got offset={clip.get('offset_ticks')} duration={clip.get('duration_ticks')}"
            )
            assert clip["offset_ticks"] == 960
            assert clip["path"] == str(wav), "a fully clamped no-op trim must not render or rewrite media"
            serious = [error for error in errors if "/api/events" not in error and "favicon" not in error]
            assert serious == []
            browser.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=5)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait(timeout=5)


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_warp_insertion_outside_unwarped_input_is_inert_browser(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    data = tmp_path / "data"
    data.mkdir(parents=True)
    sr = 24000
    t = np.arange(sr * 2) / sr
    audio = (0.16 * np.sin(2 * np.pi * 300 * t)).astype(np.float32)
    wav = data / "uploads" / "warp-outside-insert-source.wav"
    wav.parent.mkdir(parents=True, exist_ok=True)
    sf.write(wav, audio, sr)

    project = Project(title="Warp outside insertion QA")
    track = project.add_track(Track(name="Cropped Audio", type=TrackType.AUDIO, color="#e5a44f"))
    track.clips.append(AudioClip(path=str(wav), start_ticks=0, offset_ticks=960, duration_ticks=960, label="interior-crop"))
    store = ProjectStore(data / "projects")
    store.save(project)

    port = unused_port()
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(data)
    env["BDF_STUDIO_PORT"] = str(port)
    env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = f"http://127.0.0.1:{port}"
    try:
        wait_health(base)
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            try:
                page = browser.new_page(viewport={"width": 1400, "height": 900})
                errors = []
                page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
                page.goto(base + "/?qa=warp-outside-insertion", wait_until="networkidle")
                page.wait_for_selector(".arrangement-view canvas", timeout=8000)
                page.wait_for_timeout(600)

                arrangement = page.locator(".arrangement-view canvas")
                box = arrangement.bounding_box()
                assert box
                page.mouse.dblclick(box["x"] + 100, box["y"] + 24 + 31)
                page.wait_for_selector(".audio-clip-editor", timeout=6000)
                warp_card = page.locator(".v2-audio-warp-card")
                warp_card.locator(".bdf-segmented-item").nth(1).click()
                page.wait_for_timeout(500)
                enabled_clip = project_clip(base, project.id)
                assert enabled_clip["warp_active"] is True
                assert enabled_clip["path"] == str(wav)
                assert len(enabled_clip.get("warp_markers") or []) == 2
                page.wait_for_selector(".v2-audio-wave-svg", timeout=6000)

                waveform_box = page.locator(".v2-audio-waveform").bounding_box()
                assert waveform_box
                center_y = waveform_box["y"] + waveform_box["height"] * 0.52
                # Source 0.5s is in the dimmed region before the unwarped input crop
                # (source 1s..2s). It has no warp target and must not create hidden debris.
                page.mouse.dblclick(waveform_box["x"] + waveform_box["width"] * 0.25, center_y)
                page.wait_for_timeout(1100)
                after_outside = project_clip(base, project.id)
                assert len(after_outside.get("warp_markers") or []) == 2, (
                    "double-clicking outside the unwarped input must not persist hidden markers; "
                    f"got {after_outside.get('warp_markers')}"
                )
                assert after_outside["path"] == str(wav), "an inert outside click must not render or rewrite media"
                assert (after_outside["offset_ticks"], after_outside["duration_ticks"]) == (960, 960)

                page.mouse.click(waveform_box["x"] + waveform_box["width"] * 0.25, center_y, button="right")
                page.locator(".warp-context-menu button", has_text="Insert warp marker").click()
                page.wait_for_timeout(700)
                after_menu = project_clip(base, project.id)
                assert len(after_menu.get("warp_markers") or []) == 2
                assert after_menu["path"] == str(wav), "outside context-menu insertion must also stay inert"

                # The highlighted input remains editable: source 1.5s is target/source 0.5s.
                page.mouse.dblclick(waveform_box["x"] + waveform_box["width"] * 0.75, center_y)
                page.wait_for_timeout(1100)
                after_inside = project_clip(base, project.id)
                interior = [item for item in after_inside.get("warp_markers") or [] if 0.2 < item["source_seconds"] < 0.8]
                assert interior, f"valid inside-input insertion regressed: {after_inside.get('warp_markers')}"
                serious = [error for error in errors if "/api/events" not in error and "favicon" not in error]
                assert serious == []
            finally:
                browser.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=8)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait(timeout=5)


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
@pytest.mark.parametrize("edge", ["start", "end"])
def test_unwarped_active_warp_arrangement_edge_trim_is_bounded_browser(tmp_path, edge):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    data = tmp_path / "data"
    data.mkdir(parents=True)
    sr = 24000
    t = np.arange(sr * 5) / sr
    audio = (0.16 * np.sin(2 * np.pi * 260 * t)).astype(np.float32)
    wav = data / "uploads" / f"warp-arrangement-{edge}-trim-source.wav"
    wav.parent.mkdir(parents=True, exist_ok=True)
    sf.write(wav, audio, sr)

    project = Project(title=f"Warp arrangement {edge} trim QA")
    track = project.add_track(Track(name="Interior Cropped Audio", type=TrackType.AUDIO, color="#e5a44f"))
    start_ticks = 960 if edge == "start" else 0
    track.clips.append(AudioClip(path=str(wav), start_ticks=start_ticks, offset_ticks=960, duration_ticks=960, label="interior-crop"))
    clip = track.clips[0]
    _, enable_output = set_clip_warp_enabled(project, clip, True, data / "uploads")
    assert enable_output is None
    assert clip.warp_active is True
    assert clip.path == str(wav)
    store = ProjectStore(data / "projects")
    store.save(project)

    port = unused_port()
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(data)
    env["BDF_STUDIO_PORT"] = str(port)
    env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = f"http://127.0.0.1:{port}"
    try:
        wait_health(base)
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            try:
                page = browser.new_page(viewport={"width": 1400, "height": 900})
                errors = []
                page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
                page.goto(base + f"/?qa=warp-arrangement-{edge}-trim", wait_until="networkidle")
                page.wait_for_selector(".arrangement-view canvas", timeout=8000)
                page.wait_for_timeout(1000)

                arrangement = page.locator(".arrangement-view canvas")
                box = arrangement.bounding_box()
                assert box
                # Default geometry is 64px labels, 112px/beat, 480 ticks/beat,
                # and one 960-tick clip. Drag two full beats beyond the edge.
                clip_x = 64 + (start_ticks / 480) * 112
                clip_width = (960 / 480) * 112
                edge_x = clip_x if edge == "start" else clip_x + clip_width
                target_x = edge_x - 224 if edge == "start" else edge_x + 224
                y = box["y"] + 24 + 34
                page.mouse.move(box["x"] + edge_x, y)
                page.mouse.down()
                page.mouse.move(box["x"] + target_x, y, steps=7)
                page.mouse.up()
                page.wait_for_timeout(1000)

                updated = project_clip(base, project.id)
                assert (updated["start_ticks"], updated["offset_ticks"], updated["duration_ticks"]) == (start_ticks, 960, 960), (
                    f"unwarped active-warp arrangement {edge} trim must stay at the output-graph boundary; "
                    f"got start={updated.get('start_ticks')} offset={updated.get('offset_ticks')} duration={updated.get('duration_ticks')}"
                )
                assert updated["path"] == str(wav), "a fully clamped arrangement trim must not render or rewrite media"
                serious = [error for error in errors if "/api/events" not in error and "favicon" not in error]
                assert serious == []
            finally:
                browser.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=8)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait(timeout=5)


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_unwarped_inactive_arrangement_edges_keep_full_source_reextension_browser(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    data = tmp_path / "data"
    data.mkdir(parents=True)
    sr = 24000
    t = np.arange(sr * 5) / sr
    audio = (0.16 * np.sin(2 * np.pi * 260 * t)).astype(np.float32)
    wav = data / "uploads" / "unwarped-arrangement-reextension-source.wav"
    wav.parent.mkdir(parents=True, exist_ok=True)
    sf.write(wav, audio, sr)

    project = Project(title="Unwarped arrangement re-extension QA")
    track = project.add_track(Track(name="Cropped Audio", type=TrackType.AUDIO, color="#e5a44f"))
    track.clips.append(AudioClip(path=str(wav), start_ticks=960, offset_ticks=960, duration_ticks=960, label="interior-crop"))
    store = ProjectStore(data / "projects")
    store.save(project)

    port = unused_port()
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(data)
    env["BDF_STUDIO_PORT"] = str(port)
    env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = f"http://127.0.0.1:{port}"
    try:
        wait_health(base)
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            try:
                page = browser.new_page(viewport={"width": 1400, "height": 900})
                errors = []
                page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
                page.goto(base + "/?qa=unwarped-arrangement-reextension", wait_until="networkidle")
                page.wait_for_selector(".arrangement-view canvas", timeout=8000)
                page.wait_for_timeout(1000)

                arrangement = page.locator(".arrangement-view canvas")
                box = arrangement.bounding_box()
                assert box
                y = box["y"] + 24 + 34
                # First re-expand the cropped start left to source/project zero.
                start_edge_x = 64 + (960 / 480) * 112
                page.mouse.move(box["x"] + start_edge_x, y)
                page.mouse.down()
                page.mouse.move(box["x"] + start_edge_x - 224, y, steps=7)
                page.mouse.up()
                page.wait_for_timeout(900)
                widened = project_clip(base, project.id)
                assert (widened["start_ticks"], widened["offset_ticks"], widened["duration_ticks"]) == (0, 0, 1920)

                # Then re-expand the end right. Ordinary unwarped clips must still be
                # bounded by the physical 5s source rather than the warp output graph.
                end_edge_x = 64 + (1920 / 480) * 112
                page.mouse.move(box["x"] + end_edge_x, y)
                page.mouse.down()
                page.mouse.move(box["x"] + end_edge_x + 224, y, steps=7)
                page.mouse.up()
                page.wait_for_timeout(900)
                updated = project_clip(base, project.id)
                assert (updated["start_ticks"], updated["offset_ticks"], updated["duration_ticks"]) == (0, 0, 2880)
                serious = [error for error in errors if "/api/events" not in error and "favicon" not in error]
                assert serious == []
            finally:
                browser.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=8)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait(timeout=5)


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_unwarped_active_warp_arrangement_slip_is_bounded_browser(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    data = tmp_path / "data"
    data.mkdir(parents=True)
    sr = 24000
    t = np.arange(sr * 5) / sr
    audio = (0.16 * np.sin(2 * np.pi * 260 * t)).astype(np.float32)
    wav = data / "uploads" / "warp-arrangement-slip-source.wav"
    wav.parent.mkdir(parents=True, exist_ok=True)
    sf.write(wav, audio, sr)

    project = Project(title="Warp arrangement slip QA")
    track = project.add_track(Track(name="Interior Cropped Audio", type=TrackType.AUDIO, color="#e5a44f"))
    track.clips.append(AudioClip(path=str(wav), start_ticks=0, offset_ticks=960, duration_ticks=960, label="interior-crop"))
    clip = track.clips[0]
    _, enable_output = set_clip_warp_enabled(project, clip, True, data / "uploads")
    assert enable_output is None
    assert clip.warp_active is True
    assert clip.path == str(wav)
    store = ProjectStore(data / "projects")
    store.save(project)

    port = unused_port()
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(data)
    env["BDF_STUDIO_PORT"] = str(port)
    env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = f"http://127.0.0.1:{port}"
    try:
        wait_health(base)
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            try:
                page = browser.new_page(viewport={"width": 1400, "height": 900})
                errors = []
                page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
                page.goto(base + "/?qa=warp-arrangement-slip", wait_until="networkidle")
                page.wait_for_selector(".arrangement-view canvas", timeout=8000)
                page.wait_for_timeout(1000)

                arrangement = page.locator(".arrangement-view canvas")
                box = arrangement.bounding_box()
                assert box
                # Shift-drag the upper body strip of the 960-tick clip two beats right.
                # The complete 1s unwarped input/output graph is already visible, so
                # truthful slip has nowhere to move.
                start_x = box["x"] + 64 + 112
                y = box["y"] + 24 + 12
                page.keyboard.down("Shift")
                try:
                    page.mouse.move(start_x, y)
                    page.mouse.down()
                    page.mouse.move(start_x + 224, y, steps=7)
                    page.mouse.up()
                finally:
                    page.keyboard.up("Shift")
                page.wait_for_timeout(1000)

                updated = project_clip(base, project.id)
                assert (updated["start_ticks"], updated["offset_ticks"], updated["duration_ticks"]) == (0, 960, 960), (
                    "unwarped active-warp arrangement slip must stay inside the already fully visible output graph; "
                    f"got start={updated.get('start_ticks')} offset={updated.get('offset_ticks')} duration={updated.get('duration_ticks')}"
                )
                assert updated["path"] == str(wav), "a fully clamped slip must not render or rewrite media"
                serious = [error for error in errors if "/api/events" not in error and "favicon" not in error]
                assert serious == []
            finally:
                browser.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=8)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait(timeout=5)


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_unwarped_inactive_arrangement_slip_keeps_physical_source_behavior_browser(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    data = tmp_path / "data"
    data.mkdir(parents=True)
    sr = 24000
    t = np.arange(sr * 5) / sr
    audio = (0.16 * np.sin(2 * np.pi * 260 * t)).astype(np.float32)
    wav = data / "uploads" / "unwarped-arrangement-slip-source.wav"
    wav.parent.mkdir(parents=True, exist_ok=True)
    sf.write(wav, audio, sr)

    project = Project(title="Unwarped arrangement slip QA")
    track = project.add_track(Track(name="Cropped Audio", type=TrackType.AUDIO, color="#e5a44f"))
    track.clips.append(AudioClip(path=str(wav), start_ticks=0, offset_ticks=960, duration_ticks=960, label="interior-crop"))
    store = ProjectStore(data / "projects")
    store.save(project)

    port = unused_port()
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(data)
    env["BDF_STUDIO_PORT"] = str(port)
    env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = f"http://127.0.0.1:{port}"
    try:
        wait_health(base)
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            try:
                page = browser.new_page(viewport={"width": 1400, "height": 900})
                errors = []
                page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
                page.goto(base + "/?qa=unwarped-arrangement-slip", wait_until="networkidle")
                page.wait_for_selector(".arrangement-view canvas", timeout=8000)
                page.wait_for_timeout(1000)

                arrangement = page.locator(".arrangement-view canvas")
                box = arrangement.bounding_box()
                assert box
                start_x = box["x"] + 64 + 112
                y = box["y"] + 24 + 12
                page.keyboard.down("Shift")
                try:
                    page.mouse.move(start_x, y)
                    page.mouse.down()
                    page.mouse.move(start_x + 112, y, steps=5)
                    page.mouse.up()
                finally:
                    page.keyboard.up("Shift")
                page.wait_for_timeout(900)
                updated = project_clip(base, project.id)
                assert (updated["start_ticks"], updated["offset_ticks"], updated["duration_ticks"]) == (0, 1440, 960)
                serious = [error for error in errors if "/api/events" not in error and "favicon" not in error]
                assert serious == []
            finally:
                browser.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=8)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait(timeout=5)


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_unwarped_active_warp_arrangement_slip_inside_output_graph_still_moves_browser(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    data = tmp_path / "data"
    data.mkdir(parents=True)
    sr = 24000
    t = np.arange(sr * 5) / sr
    audio = (0.16 * np.sin(2 * np.pi * 260 * t)).astype(np.float32)
    wav = data / "uploads" / "warp-arrangement-positive-slip-source.wav"
    wav.parent.mkdir(parents=True, exist_ok=True)
    sf.write(wav, audio, sr)

    project = Project(title="Warp arrangement positive slip QA")
    track = project.add_track(Track(name="Interior Cropped Audio", type=TrackType.AUDIO, color="#e5a44f"))
    track.clips.append(AudioClip(path=str(wav), start_ticks=0, offset_ticks=960, duration_ticks=960, label="interior-crop"))
    clip = track.clips[0]
    _, enable_output = set_clip_warp_enabled(project, clip, True, data / "uploads")
    assert enable_output is None
    # Enable warp on the 1s unwarped input, then crop the independent output window
    # to its first half. That leaves exactly half a second of truthful slip room.
    clip.duration_ticks = 480
    assert clip.path == str(wav)
    store = ProjectStore(data / "projects")
    store.save(project)

    port = unused_port()
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(data)
    env["BDF_STUDIO_PORT"] = str(port)
    env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = f"http://127.0.0.1:{port}"
    try:
        wait_health(base)
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            try:
                page = browser.new_page(viewport={"width": 1400, "height": 900})
                errors = []
                page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
                page.goto(base + "/?qa=warp-arrangement-positive-slip", wait_until="networkidle")
                page.wait_for_selector(".arrangement-view canvas", timeout=8000)
                page.wait_for_timeout(1000)

                arrangement = page.locator(".arrangement-view canvas")
                box = arrangement.bounding_box()
                assert box
                start_x = box["x"] + 64 + 56
                y = box["y"] + 24 + 12
                page.keyboard.down("Shift")
                try:
                    page.mouse.move(start_x, y)
                    page.mouse.down()
                    page.mouse.move(start_x + 112, y, steps=5)
                    page.mouse.up()
                finally:
                    page.keyboard.up("Shift")
                page.wait_for_timeout(900)
                updated = project_clip(base, project.id)
                assert (updated["start_ticks"], updated["offset_ticks"], updated["duration_ticks"]) == (0, 1440, 480)
                assert updated["path"] == str(wav), "truthful output-crop slip must not render or rewrite media"
                serious = [error for error in errors if "/api/events" not in error and "favicon" not in error]
                assert serious == []
            finally:
                browser.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=8)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait(timeout=5)
