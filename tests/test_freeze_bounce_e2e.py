import os
import re
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from bdf_studio.core.models import MidiClip, MidiNote, Project, Track, TrackType
from bdf_studio.core.project_store import ProjectStore
from tests.browser_utils import default_browser_executable, loopback_auth_headers

ROOT = Path(__file__).resolve().parent.parent
PORT = 8918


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
def test_freeze_unfreeze_and_bounce_in_place_browser(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    data = tmp_path / "data"
    project = Project(title="M3.2 Freeze Bounce QA", bpm=120, ppq=480)
    keys = project.add_track(Track(name="Keys", type=TrackType.MIDI, volume=0.8))
    keys.midi_clips.extend([
        MidiClip(start_ticks=0, duration_ticks=960, notes=[MidiNote(start_ticks=0, duration_ticks=480, pitch=69, velocity=104)]),
        MidiClip(start_ticks=1440, duration_ticks=960, notes=[MidiNote(start_ticks=0, duration_ticks=480, pitch=72, velocity=100)]),
    ])
    ProjectStore(data / "projects").save(project)

    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(data)
    env["BDF_STUDIO_PORT"] = str(PORT)
    env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
    server = subprocess.Popen(
        [sys.executable, "-m", "bdf_studio.server.app"],
        cwd=ROOT,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    base = f"http://127.0.0.1:{PORT}"
    errors: list[str] = []

    def attach_error_probes(page, label: str):
        page.on("console", lambda message: errors.append(f"{label} console: {message.text}") if message.type == "error" else None)
        page.on(
            "requestfailed",
            lambda request: errors.append(f"{label} request failed: {request.url}")
            if "ERR_ABORTED" not in str(request.failure or "").upper() and "/api/events" not in request.url
            else None,
        )

    def saved_project():
        return httpx.get(f"{base}/api/projects/{project.id}", timeout=3, headers=loopback_auth_headers()).json()

    def wait_saved(predicate, description: str, timeout: float = 8.0):
        deadline = time.time() + timeout
        last = None
        while time.time() < deadline:
            try:
                last = saved_project()
                if predicate(last):
                    return last
            except Exception:
                pass
            time.sleep(0.12)
        raise AssertionError(f"project did not satisfy {description}; last={last}")

    def open_track_menu(page):
        page.locator(".track-menu-button").first.click()
        page.wait_for_selector(".track-context-menu", timeout=3000)

    def open_mixer(page):
        if page.locator(".mixer-panel").count() == 0:
            page.get_by_label("Toggle mixer", exact=True).click()
        page.wait_for_selector(".mixer-panel", timeout=4000)

    def close_mixer(page):
        if page.locator(".mixer-panel").count():
            page.get_by_label("Toggle mixer", exact=True).click()
            page.wait_for_selector(".mixer-panel", state="detached", timeout=4000)

    try:
        wait_health(base)
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            context = browser.new_context(viewport={"width": 1400, "height": 900}, locale="en-US")
            page = context.new_page()
            attach_error_probes(page, "main")
            page.goto(base + "/?qa=m32-freeze-bounce", wait_until="networkidle")
            page.wait_for_selector(".arrangement-view canvas", timeout=7000)

            open_track_menu(page)
            page.get_by_role("menuitem", name="Freeze track", exact=True).click()
            saved = wait_saved(lambda item: item["tracks"][0].get("frozen"), "frozen track state", timeout=12)
            frozen_clip_id = saved["tracks"][0]["frozen"]["audio_clip_id"]
            assert saved["tracks"][0]["frozen"]["sample_rate"] == 48000
            assert any(clip["id"] == frozen_clip_id for clip in saved["tracks"][0]["clips"])
            page.wait_for_selector(".freeze-badge", timeout=4000)

            # Mixer/mute state is downstream live control rather than baked source data.
            page.locator(".track-mute").first.click()
            wait_saved(lambda item: item["tracks"][0]["mute"] is True, "live mute while frozen")
            page.locator(".track-mute").first.click()
            wait_saved(lambda item: item["tracks"][0]["mute"] is False, "live unmute while frozen")

            # The baked waveform is the active arrangement representation, but the
            # preserved score remains inspectable through an explicit read-only path.
            arrangement = page.locator(".arrangement-view canvas").bounding_box()
            assert arrangement
            page.mouse.click(arrangement["x"] + 150, arrangement["y"] + 48, button="right")
            page.wait_for_selector(".arrangement-context-menu", timeout=3000)
            page.get_by_role("button", name="Inspect frozen source", exact=True).click()
            page.wait_for_selector(".general-midi-editor", timeout=4000)
            assert "MIDI Clip" in page.locator(".general-midi-editor").inner_text()
            assert "Keys" in page.locator(".general-midi-editor").inner_text()
            page.get_by_label("Close Clip Editor", exact=True).click()
            page.wait_for_selector(".general-midi-editor", state="detached", timeout=4000)

            # Deleting the frozen PCM representation is a locked source edit. The menu
            # action is still visible because discovery is allowed, but the workstation
            # mutation guard must refuse it before any durable project write.
            arrangement = page.locator(".arrangement-view canvas").bounding_box()
            assert arrangement
            page.mouse.click(arrangement["x"] + 150, arrangement["y"] + 48, button="right")
            page.wait_for_selector(".arrangement-context-menu", timeout=3000)
            page.get_by_role("button", name=re.compile(r"^Delete\b")).click()
            page.wait_for_selector(".arrangement-tool-feedback .clip-tool-error", timeout=3000)
            assert "frozen" in page.locator(".arrangement-tool-feedback .clip-tool-error").inner_text().lower()
            saved_after_blocked_delete = saved_project()
            assert any(clip["id"] == frozen_clip_id for clip in saved_after_blocked_delete["tracks"][0]["clips"])

            # Fresh frozen playback uses the decoded cache through the normal transport;
            # the real mixer analyser must meter it rather than merely starting silently.
            open_mixer(page)
            fader = page.get_by_label("Keys volume", exact=True)
            fader.focus()
            for _ in range(10):
                page.keyboard.press("ArrowDown")
            wait_saved(lambda item: float(item["tracks"][0]["volume"]) < 0.75, "live fader while frozen")
            page.get_by_label("Play", exact=True).click()
            page.wait_for_selector('button[aria-label="Pause"]', timeout=5000)
            meter_deadline = time.time() + 4
            metered = False
            while time.time() < meter_deadline and not metered:
                # Vertical mixer meters fill by clipping from the top: inset(100% ...) is silence.
                clips = page.locator(f'.mixer-strip[data-track-id="{keys.id}"] .level-meter-fill').evaluate_all(
                    "nodes => nodes.map(node => node.style.clipPath || '')"
                )
                metered = any(value.startswith("inset(") and float(value[len("inset("):].split("%")[0]) < 99 for value in clips)
                if not metered:
                    page.wait_for_timeout(80)
            assert metered, "frozen cache playback did not reach the track meter"
            page.get_by_label("Pause", exact=True).click()
            close_mixer(page)

            # Reload persistence: the cache state, locked hash, and badge survive exactly.
            page.reload(wait_until="networkidle")
            page.wait_for_selector(".freeze-badge", timeout=5000)
            saved = saved_project()
            assert saved["tracks"][0]["frozen"]["audio_clip_id"] == frozen_clip_id

            # A tempo edit is legal project context, but makes the baked PCM honestly stale.
            tempo = page.get_by_label("Tempo BPM", exact=True)
            tempo.click()
            tempo.fill("90")
            wait_saved(lambda item: float(item["bpm"]) == 90.0, "tempo context edit")
            page.wait_for_selector(".freeze-badge.stale", timeout=4000)

            open_track_menu(page)
            page.get_by_role("menuitem", name="Re-freeze track", exact=True).click()
            saved = wait_saved(
                lambda item: item["tracks"][0].get("frozen") and item["tracks"][0]["frozen"]["audio_clip_id"] != frozen_clip_id,
                "replacement freeze cache after tempo change",
                timeout=12,
            )
            refrozen_clip_id = saved["tracks"][0]["frozen"]["audio_clip_id"]
            page.wait_for_selector(".freeze-badge:not(.stale)", timeout=4000)

            open_track_menu(page)
            page.get_by_role("menuitem", name="Unfreeze track", exact=True).click()
            saved = wait_saved(lambda item: item["tracks"][0].get("frozen") is None, "unfrozen track")
            assert len(saved["tracks"][0]["midi_clips"]) == 2
            assert all(clip["id"] != refrozen_clip_id for clip in saved["tracks"][0]["clips"])

            # Freeze/unfreeze server mutations are normal undoable whole-project states.
            page.get_by_label("Undo", exact=True).click()
            wait_saved(lambda item: item["tracks"][0].get("frozen"), "undo unfreeze")
            page.get_by_label("Redo", exact=True).click()
            saved = wait_saved(lambda item: item["tracks"][0].get("frozen") is None, "redo unfreeze")
            assert len(saved["tracks"][0]["midi_clips"]) == 2

            # Bounce one non-overlapping MIDI clip in place. It becomes a measured,
            # standard PCM AudioClip while the other MIDI clip remains intact.
            arrangement = page.locator(".arrangement-view canvas").bounding_box()
            assert arrangement
            page.mouse.click(arrangement["x"] + 150, arrangement["y"] + 48, button="right")
            page.wait_for_selector(".midi-arrangement-menu", timeout=3000)
            page.get_by_role("button", name="Bounce clip in place", exact=True).click()
            saved = wait_saved(
                lambda item: len(item["tracks"][0]["clips"]) == 1 and len(item["tracks"][0]["midi_clips"]) == 1,
                "selected clip bounce replacement",
                timeout=12,
            )
            bounced_clip = saved["tracks"][0]["clips"][0]
            assert bounced_clip["duration_ticks"] == 960
            assert Path(bounced_clip["path"]).exists()
            assert "track_insert_effects" in bounced_clip["processing_history"][0]["not_baked"]

            # Whole-track bounce to a new audio lane copies the live mix chain and leaves
            # no active duplicate source notes/clips on the original lane.
            open_track_menu(page)
            page.get_by_role("menuitem", name="Bounce track to new audio track", exact=True).click()
            saved = wait_saved(lambda item: len(item["tracks"]) == 2, "new bounce audio track", timeout=12)
            assert saved["tracks"][1]["type"] == "audio"
            assert len(saved["tracks"][1]["clips"]) == 1
            assert saved["tracks"][0]["midi_clips"] == []
            assert saved["tracks"][0]["clips"] == []
            new_track_clip = saved["tracks"][1]["clips"][0]
            assert Path(new_track_clip["path"]).exists()

            # Server-adopted bounce mutations participate in normal undo/redo.
            undo_button = page.get_by_test_id("undo-button")
            assert not undo_button.is_disabled()
            undo_button.click()
            wait_saved(lambda item: len(item["tracks"]) == 1, "undo whole-track bounce")
            page.get_by_label("Redo", exact=True).click()
            wait_saved(lambda item: len(item["tracks"]) == 2, "redo whole-track bounce")

            page.reload(wait_until="networkidle")
            page.wait_for_selector(".arrangement-view canvas", timeout=6000)
            assert len(saved_project()["tracks"]) == 2

            # Chinese copy is real localized UI, including freeze/bounce actions.
            zh = context.new_page()
            attach_error_probes(zh, "zh")
            zh.goto(base + "/?qa=m32-freeze-bounce-zh&lang=zh-CN", wait_until="networkidle")
            zh.wait_for_selector(".arrangement-view canvas", timeout=7000)
            zh.locator(".track-menu-button").first.click()
            zh.wait_for_selector(".track-context-menu", timeout=3000)
            menu_text = zh.locator(".track-context-menu").inner_text()
            assert "冻结轨道" in menu_text
            assert "原地落轨" in menu_text
            assert "落轨到新音频轨" in menu_text
            zh.close()

            assert errors == []
            context.close()
            browser.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=3)
        except subprocess.TimeoutExpired:
            server.kill()
