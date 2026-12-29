import json
import os
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from bdf_studio.core.models import (
    AudioClip,
    Note,
    Project,
    Track,
    TrackType,
    VocalClip,
    ensure_track_vocal_clip_integrity,
)
from bdf_studio.core.project_store import ProjectStore
from tests.browser_utils import default_browser_executable, loopback_auth_headers, open_studio_tab
from tests.test_audio_file_drag_import import write_wav

ROOT = Path(__file__).resolve().parent.parent
ARTIFACTS = ROOT / "artifacts" / "e2e_screenshots" / "interaction_layers_edge_qa"
PPQ = 480
PX_PER_BEAT = 112
LABEL_WIDTH = 0  # the arrangement canvas has no label gutter; the track rail is a separate element


def wait_health(base: str):
    deadline = time.time() + 10
    while time.time() < deadline:
        try:
            if httpx.get(f"{base}/api/health", timeout=0.5, headers=loopback_auth_headers()).status_code == 200:
                return
        except Exception:
            time.sleep(0.1)
    raise RuntimeError("server did not start")


def track_name_fits_rail(page, box) -> bool:
    rail = page.locator(".track-list.v2-track-rail").first.bounding_box()
    assert rail
    return box["x"] >= rail["x"] - 0.5 and box["x"] + box["width"] <= rail["x"] + rail["width"] + 0.5


def media_indicator_state(page):
    return page.evaluate(
        """() => {
          const el = document.querySelector('.media-drop-indicator')
          if (!el) return null
          const cs = getComputedStyle(el)
          return {
            hidden: el.hidden,
            display: cs.display,
            left: el.style.left,
            top: el.style.top,
            height: el.style.height,
            color: cs.backgroundColor,
          }
        }"""
    )


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_popup_layers_media_alt_indicator_edge_autoscroll_and_track_title_browser(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    data = tmp_path / "data"
    (data / "uploads").mkdir(parents=True)
    media = write_wav(data / "uploads" / "probe.wav", 1.0, 220.0)
    project = Project(title="M2.4 Interaction QA", ppq=PPQ)
    vocal = project.add_track(Track(name="Vocal lane", type=TrackType.VOCAL))
    seed_clip = VocalClip(name="seed", start_ticks=0, duration_ticks=3840)
    vocal.vocal_clips.append(seed_clip)
    vocal.notes.append(Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="你", clip_id=seed_clip.id))
    ensure_track_vocal_clip_integrity(vocal, project.ppq)
    long_track_name = "Audio lane with an extremely long descriptive name for overflow probing"
    audio = project.add_track(Track(name=long_track_name, type=TrackType.AUDIO))
    audio.clips.append(AudioClip(path=str(media), start_ticks=0, duration_ticks=480, label="probe"))
    for index in range(14):
        project.add_track(Track(name=f"Filler {index}", type=TrackType.AUDIO))
    ProjectStore(data / "projects").save(project)

    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(data)
    env["BDF_STUDIO_PORT"] = "8898"
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = "http://127.0.0.1:8898"
    results = {"console_errors": []}
    try:
        wait_health(base)

        def saved_project():
            return httpx.get(f"{base}/api/projects/{project.id}", timeout=3, headers=loopback_auth_headers()).json()

        def note_count():
            saved = saved_project()
            track = next(item for item in saved["tracks"] if item["id"] == vocal.id)
            return len(track["notes"])

        def wait_note_count(expected: int, timeout: float = 5.0):
            deadline = time.time() + timeout
            while time.time() < deadline:
                if note_count() == expected:
                    return
                time.sleep(0.12)
            raise AssertionError(f"note count did not become {expected}; current={note_count()}")

        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            page = browser.new_page(viewport={"width": 1400, "height": 900}, locale="en-US")
            errors = []
            page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
            page.on(
                "requestfailed",
                lambda request: errors.append(f"request failed: {request.url}")
                if "ERR_ABORTED" not in str(request.failure or "").upper() and "/api/events" not in request.url
                else None,
            )
            page.goto(base + "/?qa=m24-interaction-layers-edge", wait_until="networkidle")
            page.wait_for_selector(".arrangement-view canvas", timeout=5000)
            page.wait_for_selector(".piano-roll-canvas", timeout=5000)
            page.wait_for_timeout(800)
            baseline_notes = note_count()
            assert baseline_notes == 1

            # A dismissal click on an editable piano-roll canvas closes the arrangement
            # menu but is consumed before it can draw a note. The next ordinary click
            # is not swallowed, proving the consumption is limited to the dismissal click.
            page.locator('button[title*="Note Brush"]').first.click()
            arrangement_box = page.locator(".arrangement-view canvas").bounding_box()
            piano_box = page.locator(".piano-roll-canvas").bounding_box()
            assert arrangement_box and piano_box
            page.mouse.click(arrangement_box["x"] + 186, arrangement_box["y"] + 50, button="right")
            page.wait_for_selector(".arrangement-context-menu", timeout=3000)

            # Opening the shortcut modal without a pointer gesture keeps the arrangement
            # menu underneath it. Escape must close only the topmost modal; a second
            # Escape then closes the arrangement menu.
            page.keyboard.press("Shift+Slash")
            page.wait_for_selector(".shortcut-help-modal", timeout=4000)
            assert page.locator(".arrangement-context-menu").count() == 1
            page.keyboard.press("Escape")
            page.wait_for_selector(".shortcut-help-modal", state="detached", timeout=4000)
            assert page.locator(".arrangement-context-menu").count() == 1
            page.keyboard.press("Escape")
            page.wait_for_function("document.querySelectorAll('.arrangement-context-menu').length === 0", timeout=3000)

            page.mouse.click(arrangement_box["x"] + 186, arrangement_box["y"] + 50, button="right")
            page.wait_for_selector(".arrangement-context-menu", timeout=3000)
            piano_x = piano_box["x"] + 630
            piano_y = piano_box["y"] + 100
            page.mouse.click(piano_x, piano_y)
            page.wait_for_function("document.querySelectorAll('.arrangement-context-menu').length === 0", timeout=3000)
            page.wait_for_timeout(450)
            assert note_count() == baseline_notes
            page.mouse.click(piano_x, piano_y)
            wait_note_count(baseline_notes + 1)

            # DawSelect is a portal nested inside the Voice Library layer. Escape closes
            # only the topmost select first; a second Escape closes the parent library.
            page.locator(".rail-global-toggles .voice-library-toggle, .v2-rail-head .voice-library-toggle").first.click()
            page.wait_for_selector(".voice-library-popover", timeout=3000)
            page.locator(".voice-library-controls .bdf-select").first.click()
            page.wait_for_selector(".bdf-select-menu", timeout=3000)
            page.keyboard.press("Escape")
            page.wait_for_function("document.querySelectorAll('.bdf-select-menu').length === 0", timeout=3000)
            assert page.locator(".voice-library-popover").count() == 1
            page.keyboard.press("Escape")
            page.wait_for_function("document.querySelectorAll('.voice-library-popover').length === 0", timeout=3000)

            # The unpinned Studio drawer uses the same click-through rule even though it
            # remains a bespoke app-level surface rather than a stacked transient layer.
            open_studio_tab(page, "library")
            assert page.locator(".studio-drawer").count() == 1
            before_drawer_click = note_count()
            page.mouse.click(piano_x + 30, piano_y)
            page.wait_for_function("document.querySelectorAll('.studio-drawer').length === 0", timeout=3000)
            page.wait_for_timeout(350)
            assert note_count() == before_drawer_click

            # Native HTML5 media-library drag with Alt: the persistent imperative indicator
            # must already be visible before mouseup, then placement must use the exact
            # unsnapped Alt tick and the indicator must clear after the real drop.
            open_studio_tab(page, "library")
            media_row = page.locator(".media-row").first
            media_row.wait_for(timeout=5000)
            # Opening the drawer squeezes the track rail by a fraction of a pixel until the canvas is
            # redrawn. Measure only once the canvas has stopped moving.
            page.wait_for_function(
                """() => new Promise(resolve => {
                  const left = () => document.querySelector('.arrangement-view canvas').getBoundingClientRect().left
                  const before = left()
                  setTimeout(() => resolve(left() === before), 200)
                })""",
                timeout=5000,
            )
            arrangement_box = page.locator(".arrangement-view canvas").bounding_box()
            assert arrangement_box
            page.evaluate(
                """() => {
                  window.__m24DragLog = []
                  for (const type of ['dragstart', 'dragenter', 'dragover', 'dragleave', 'drop', 'dragend']) {
                    document.addEventListener(type, event => window.__m24DragLog.push({
                      type, x: event.clientX, y: event.clientY,
                      target: event.target?.className || event.target?.tagName,
                      types: [...(event.dataTransfer?.types || [])],
                    }), true)
                  }
                }"""
            )
            row_box = media_row.bounding_box()
            assert row_box
            target_content_x = 440
            target_content_y = 117  # second row (the audio lane): 24 + 62 + 31
            target_x = arrangement_box["x"] + target_content_x
            target_y = arrangement_box["y"] + target_content_y
            expected_ticks = round((target_content_x - LABEL_WIDTH) / PX_PER_BEAT * PPQ)
            expected_left = LABEL_WIDTH + (expected_ticks / PPQ) * PX_PER_BEAT
            before_media_tracks = saved_project()["tracks"]
            audio_before = next(item for item in before_media_tracks if item["id"] == audio.id)
            audio_clip_count = len(audio_before["clips"])
            track_count = len(before_media_tracks)

            page.keyboard.down("Alt")
            page.mouse.move(row_box["x"] + row_box["width"] / 2, row_box["y"] + 8)
            page.mouse.down()
            page.mouse.move(row_box["x"] + row_box["width"] / 2 - 18, row_box["y"] + 18, steps=3)
            page.wait_for_timeout(80)
            page.mouse.move((row_box["x"] + target_x) / 2, (row_box["y"] + target_y) / 2, steps=3)
            page.mouse.move(target_x, target_y, steps=1)
            page.wait_for_timeout(30)
            pre_drop_indicator = media_indicator_state(page)
            assert pre_drop_indicator and pre_drop_indicator["hidden"] is False and pre_drop_indicator["display"] == "block"
            assert float(pre_drop_indicator["left"].removesuffix("px")) == pytest.approx(expected_left, abs=1.0)
            assert float(pre_drop_indicator["top"].removesuffix("px")) == pytest.approx(86, abs=1.0)
            assert float(pre_drop_indicator["height"].removesuffix("px")) == pytest.approx(62, abs=1.0)
            assert pre_drop_indicator["color"] == "rgb(103, 232, 249)"
            page.mouse.up()
            page.keyboard.up("Alt")
            page.wait_for_timeout(250)
            post_drop_indicator = media_indicator_state(page)
            assert post_drop_indicator and post_drop_indicator["hidden"] is True

            deadline = time.time() + 15
            while time.time() < deadline:
                saved = saved_project()
                saved_audio = next(item for item in saved["tracks"] if item["id"] == audio.id)
                if len(saved_audio["clips"]) > audio_clip_count:
                    break
                time.sleep(0.2)
            saved = saved_project()
            saved_audio = next(item for item in saved["tracks"] if item["id"] == audio.id)
            assert len(saved["tracks"]) == track_count
            assert len(saved_audio["clips"]) == audio_clip_count + 1
            placed = saved_audio["clips"][-1]
            assert placed["start_ticks"] == expected_ticks
            assert placed["duration_ticks"] > 0

            # The non-Alt path remains musical-grid snapped rather than accidentally
            # inheriting the Alt fine-placement behavior. The default fixed grid is a
            # quarter beat (PPQ / 4 = 120 ticks), so x=200 is deliberately off-grid.
            normal_content_x = 200
            normal_raw_ticks = round((normal_content_x - LABEL_WIDTH) / PX_PER_BEAT * PPQ)
            normal_snapped_ticks = round(normal_raw_ticks / (PPQ / 4)) * (PPQ // 4)
            assert normal_raw_ticks != normal_snapped_ticks
            normal_expected_left = LABEL_WIDTH + (normal_snapped_ticks / PPQ) * PX_PER_BEAT
            normal_clip_count = len(saved_audio["clips"])
            existing_clip_ids = {item["id"] for item in saved_audio["clips"]}
            row_box = media_row.bounding_box()
            assert row_box
            normal_x = arrangement_box["x"] + normal_content_x
            page.mouse.move(row_box["x"] + row_box["width"] / 2, row_box["y"] + 8)
            page.mouse.down()
            page.mouse.move(row_box["x"] + row_box["width"] / 2 - 18, row_box["y"] + 18, steps=3)
            page.wait_for_timeout(60)
            page.mouse.move(normal_x, target_y, steps=4)
            page.wait_for_timeout(35)
            normal_pre_drop_indicator = media_indicator_state(page)
            assert normal_pre_drop_indicator and normal_pre_drop_indicator["hidden"] is False
            assert float(normal_pre_drop_indicator["left"].removesuffix("px")) == pytest.approx(normal_expected_left, abs=1.0)
            page.mouse.up()
            deadline = time.time() + 15
            while time.time() < deadline:
                saved = saved_project()
                saved_audio = next(item for item in saved["tracks"] if item["id"] == audio.id)
                if len(saved_audio["clips"]) > normal_clip_count:
                    break
                time.sleep(0.2)
            saved_audio = next(item for item in saved_project()["tracks"] if item["id"] == audio.id)
            assert len(saved_audio["clips"]) == normal_clip_count + 1
            normal_placed = next(item for item in saved_audio["clips"] if item["id"] not in existing_clip_ids)
            assert normal_placed["start_ticks"] == normal_snapped_ticks

            # Leaving the arrangement without dropping clears the feedback after the
            # bounded grace interval and does not mutate the project.
            clips_before_leave = len(saved_audio["clips"])
            row_box = media_row.bounding_box()
            assert row_box
            piano_box = page.locator(".piano-roll-canvas").bounding_box()
            assert piano_box
            page.mouse.move(row_box["x"] + row_box["width"] / 2, row_box["y"] + 8)
            page.mouse.down()
            page.mouse.move(row_box["x"] + row_box["width"] / 2 - 18, row_box["y"] + 18, steps=3)
            page.wait_for_timeout(60)
            page.mouse.move(arrangement_box["x"] + 456, arrangement_box["y"] + 117, steps=3)
            page.wait_for_timeout(40)
            assert media_indicator_state(page)["hidden"] is False
            page.mouse.move(piano_box["x"] + 510, piano_box["y"] + 160, steps=3)
            page.wait_for_timeout(240)
            leave_indicator = media_indicator_state(page)
            assert leave_indicator and leave_indicator["hidden"] is True
            page.mouse.up()
            page.wait_for_timeout(350)
            saved_after_leave = saved_project()
            saved_audio_after_leave = next(item for item in saved_after_leave["tracks"] if item["id"] == audio.id)
            assert len(saved_after_leave["tracks"]) == track_count
            assert len(saved_audio_after_leave["clips"]) == clips_before_leave

            # Close the drawer so the right arrangement edge is a real editable-canvas edge.
            page.keyboard.press("Escape")
            page.wait_for_function("document.querySelectorAll('.studio-drawer').length === 0", timeout=3000)

            # Vertical edge autoscroll is real arrangement scrollTop movement while a
            # marquee is held stationary at the lower edge, and it stops after pointerup.
            view_box = page.locator(".arrangement-view").bounding_box()
            canvas_box = page.locator(".arrangement-view canvas").bounding_box()
            assert view_box and canvas_box
            start_x = canvas_box["x"] + 356
            start_y = canvas_box["y"] + 70  # vocal-row marquee; selecting another track would collapse the editor mid-gesture
            edge_y = view_box["y"] + view_box["height"] - 2
            page.mouse.move(start_x, start_y)
            page.mouse.down()
            page.mouse.move(start_x, edge_y, steps=5)
            page.wait_for_timeout(650)
            scroll_during = page.locator(".arrangement-view").evaluate("el => el.scrollTop")
            assert scroll_during > 5
            page.mouse.up()
            page.wait_for_timeout(200)
            scroll_after_up = page.locator(".arrangement-view").evaluate("el => el.scrollTop")
            page.wait_for_timeout(450)
            scroll_later = page.locator(".arrangement-view").evaluate("el => el.scrollTop")
            assert scroll_later == pytest.approx(scroll_after_up, abs=0.5)

            # Horizontal edge autoscroll compensates the active clip-drag coordinate.
            # The final musical displacement must exceed what the pointer's screen-space
            # movement alone could explain, even though selecting the audio clip may change
            # the lower editor surface during the drag.
            page.locator(".arrangement-view").evaluate("el => { el.scrollTop = 0 }")
            page.wait_for_timeout(250)
            view_box = page.locator(".arrangement-view").bounding_box()
            canvas_box = page.locator(".arrangement-view canvas").bounding_box()
            assert view_box and canvas_box
            before_drag = saved_project()
            audio_before_drag = next(item for item in before_drag["tracks"] if item["id"] == audio.id)
            original_clip_id = audio_before_drag["clips"][0]["id"]
            original_clip_start = audio_before_drag["clips"][0]["start_ticks"]
            start_x = canvas_box["x"] + 36
            start_y = canvas_box["y"] + 94  # top grab strip of the second row
            edge_x = view_box["x"] + view_box["width"] - 2
            page.mouse.move(start_x, start_y)
            page.mouse.down()
            page.mouse.move(edge_x, start_y, steps=10)
            page.wait_for_timeout(850)
            page.mouse.up()
            deadline = time.time() + 5
            dragged_start = original_clip_start
            while time.time() < deadline:
                saved = saved_project()
                audio_saved = next(item for item in saved["tracks"] if item["id"] == audio.id)
                dragged_clip = next(item for item in audio_saved["clips"] if item["id"] == original_clip_id)
                dragged_start = dragged_clip["start_ticks"]
                if dragged_start != original_clip_start:
                    break
                time.sleep(0.12)
            assert dragged_start != original_clip_start
            no_scroll_ticks = (edge_x - start_x) / PX_PER_BEAT * PPQ
            assert dragged_start - original_clip_start > no_scroll_ticks + 500
            page.wait_for_timeout(500)
            saved_later = saved_project()
            audio_later = next(item for item in saved_later["tracks"] if item["id"] == audio.id)
            assert next(item for item in audio_later["clips"] if item["id"] == original_clip_id)["start_ticks"] == dragged_start

            # Long track names expose the complete native title while remaining directly editable.
            track_input = page.locator(".track-name").nth(1)
            assert track_input.get_attribute("title") == long_track_name
            english_track_box = track_input.bounding_box()
            # Stage 4A widened the rail headers on purpose; a long name must still stay inside the rail.
            assert english_track_box and track_name_fits_rail(page, english_track_box)
            edited_name = "Edited audio lane with an even longer complete native hover name"
            track_input.fill(edited_name)
            track_input.press("Enter")
            assert track_input.get_attribute("title") == edited_name
            deadline = time.time() + 5
            while time.time() < deadline:
                saved = saved_project()
                if next(item for item in saved["tracks"] if item["id"] == audio.id)["name"] == edited_name:
                    break
                time.sleep(0.12)
            saved = saved_project()
            assert next(item for item in saved["tracks"] if item["id"] == audio.id)["name"] == edited_name

            page.goto(base + "/?qa=m24-interaction-layers-edge&lang=zh", wait_until="networkidle")
            page.wait_for_selector(".track-name", timeout=5000)
            zh_track_input = page.locator(".track-name").nth(1)
            assert zh_track_input.get_attribute("title") == edited_name
            zh_track_box = zh_track_input.bounding_box()
            assert zh_track_box and track_name_fits_rail(page, zh_track_box)

            ARTIFACTS.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(ARTIFACTS / "01_interaction_layers_edge.png"), full_page=True)
            results.update(
                {
                    "layer_click_baseline_notes": baseline_notes,
                    "media_expected_ticks": expected_ticks,
                    "media_placed": placed,
                    "pre_drop_indicator": pre_drop_indicator,
                    "post_drop_indicator": post_drop_indicator,
                    "normal_pre_drop_indicator": normal_pre_drop_indicator,
                    "normal_placed": normal_placed,
                    "leave_indicator": leave_indicator,
                    "vertical_scroll": {"during": scroll_during, "after_up": scroll_after_up, "later": scroll_later},
                    "horizontal_drag": {"before": original_clip_start, "after": dragged_start, "no_scroll_ticks": no_scroll_ticks},
                    "track_title_layout": {"english_width": english_track_box["width"], "zh_width": zh_track_box["width"], "title": edited_name},
                    "drag_log": page.evaluate("window.__m24DragLog"),
                }
            )
            browser.close()
        results["console_errors"] = [error for error in errors if "/api/events" not in error and "favicon" not in error]
        assert results["console_errors"] == []
    finally:
        server.terminate()
        try:
            server.wait(timeout=5)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait(timeout=5)
    if ARTIFACTS.exists():
        (ARTIFACTS / "results.json").write_text(json.dumps(results, indent=2, ensure_ascii=False))
