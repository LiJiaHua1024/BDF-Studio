import json
import os
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest
from PIL import Image

from bdf_studio.core.midi_clips import create_midi_track
from bdf_studio.core.models import MidiClip, MidiNote, Note, Project, Track, TrackType, VocalClip
from bdf_studio.core.project_store import ProjectStore
from tests.browser_utils import default_browser_executable, loopback_auth_headers, open_studio_tab

ROOT = Path(__file__).resolve().parent.parent
ARTIFACTS = ROOT / "artifacts/e2e_screenshots/arrangement_score_export_qa"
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


def x_for_tick(ticks: int) -> float:
    return LABEL_WIDTH + (ticks / PPQ) * PX_PER_BEAT


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_arrangement_selection_exports_score_range_browser(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    data = tmp_path / "data"
    project = Project(title="Arrangement Score Export", ppq=PPQ)
    vocal = Track(name="Lead Vocal", type=TrackType.VOCAL)
    project.tracks.append(vocal)
    active_clip = VocalClip(name="Active", start_ticks=240, duration_ticks=240)
    disabled_clip = VocalClip(name="Disabled", start_ticks=480, duration_ticks=720, disabled=True)
    vocal.vocal_clips = [active_clip, disabled_clip]
    vocal.notes = [
        Note(start_ticks=240, duration_ticks=240, pitch=62, lyric="lo", clip_id=active_clip.id),
        Note(start_ticks=480, duration_ticks=240, pitch=64, lyric="muted", clip_id=disabled_clip.id),
    ]
    midi_track = create_midi_track(project, "Keys")
    midi_track.midi_clips = [MidiClip(start_ticks=0, duration_ticks=1920, name="Riff", notes=[
        MidiNote(start_ticks=0, duration_ticks=960, pitch=60, velocity=100),
        MidiNote(start_ticks=960, duration_ticks=480, pitch=64, velocity=96),
    ])]
    store = ProjectStore(data / "projects")
    store.save(project)

    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(data)
    env["BDF_STUDIO_PORT"] = "8829"
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = "http://127.0.0.1:8829"
    try:
        wait_health(base)
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            page = browser.new_page(viewport={"width": 1400, "height": 900}, accept_downloads=True)
            errors = []
            page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
            page.goto(f"{base}/?qa=arrangement-score-export", wait_until="networkidle")
            page.wait_for_timeout(900)
            box = page.locator(".arrangement-view canvas").bounding_box()
            assert box

            # Start in the blank lower part of the vocal row before the note group,
            # then drag across both score rows. The selection covers x=0..960 after
            # the arrangement's musical snap.
            page.mouse.move(box["x"] + x_for_tick(0) + 3, box["y"] + 50)
            page.mouse.down()
            page.mouse.move(box["x"] + x_for_tick(960), box["y"] + 110, steps=8)
            page.mouse.up()
            page.wait_for_timeout(260)
            ARTIFACTS.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(ARTIFACTS / "01_score_range_selection.png"), full_page=True)
            with Image.open(ARTIFACTS / "01_score_range_selection.png") as image:
                inside_xy = (int(box["x"] + x_for_tick(480)), int(box["y"] + 40))
                outside_xy = (int(box["x"] + x_for_tick(1080)), int(box["y"] + 40))
                assert image.getpixel(inside_xy)[:3] != image.getpixel(outside_xy)[:3]

            page.mouse.click(box["x"] + x_for_tick(480), box["y"] + 76, button="right")
            page.wait_for_selector(".arrangement-export-actions", timeout=3000)
            mid_href = page.locator('.arrangement-export-actions a', has_text='MID').get_attribute('href')
            uf_href = page.locator('.arrangement-export-actions a', has_text='UFDATA').get_attribute('href')
            assert mid_href and 'start_ticks=0' in mid_href and 'end_ticks=960' in mid_href
            assert uf_href and 'start_ticks=0' in uf_href and 'end_ticks=960' in uf_href
            assert vocal.id in mid_href and midi_track.id in mid_href
            assert vocal.id in uf_href and midi_track.id in uf_href
            page.screenshot(path=str(ARTIFACTS / "02_score_export_menu.png"), full_page=True)

            with page.expect_download() as download_info:
                page.locator('.arrangement-export-actions a', has_text='UFDATA').click()
            download = download_info.value
            target = ARTIFACTS / "selection.ufdata"
            download.save_as(target)
            payload = json.loads(target.read_text(encoding="utf-8"))
            assert len(payload["project"]["tracks"]) == 1
            assert payload["project"]["tracks"][0]["name"] == "Lead Vocal"
            assert payload["project"]["tracks"][0]["notes"] == [{
                "key": 62,
                "tickOn": 240,
                "tickOff": 480,
                "lyric": "lo",
                "phoneme": None,
            }]

            # The same marquee selection is surfaced in the Export panel, where
            # UFDATA lyric/phoneme/merge options remain user-controlled.
            open_studio_tab(page, "export")
            page.locator('.export-range-control select').select_option('arrangement')
            page.wait_for_timeout(160)
            panel_mid = page.locator('a.export-button', has_text='MID').get_attribute('href')
            panel_uf = page.locator('a.export-button', has_text='UFDATA').get_attribute('href')
            assert panel_mid and 'start_ticks=0' in panel_mid and 'end_ticks=960' in panel_mid
            assert panel_uf and 'start_ticks=0' in panel_uf and 'end_ticks=960' in panel_uf
            assert vocal.id in panel_mid and midi_track.id in panel_mid
            assert vocal.id in panel_uf and midi_track.id in panel_uf
            assert 'include_lyrics=true' in panel_uf and 'include_phonemes=true' in panel_uf and 'merge_tracks=false' in panel_uf
            page.locator('.right-panel').evaluate("el => el.scrollTop = el.scrollHeight")
            page.wait_for_timeout(120)
            page.screenshot(path=str(ARTIFACTS / "03_export_panel_arrangement_selection.png"), full_page=True)

            assert not errors, errors
            browser.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=4)
        except subprocess.TimeoutExpired:
            server.kill()
