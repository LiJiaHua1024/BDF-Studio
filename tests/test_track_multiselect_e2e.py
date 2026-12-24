import os
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from tests.browser_utils import default_browser_executable, loopback_auth_headers

ROOT = Path(__file__).resolve().parent.parent
ARTIFACTS = ROOT / "artifacts/e2e_screenshots/track_multiselect_qa"


def wait_health(base: str):
    deadline = time.time() + 10
    while time.time() < deadline:
        try:
            if httpx.get(f"{base}/api/health", timeout=0.5, headers=loopback_auth_headers()).status_code == 200:
                return
        except Exception:
            time.sleep(0.1)
    raise RuntimeError("server did not start")


def _wait_until(page, predicate, timeout_ms: int = 3000):
    deadline = time.time() + timeout_ms / 1000.0
    last = None
    while time.time() < deadline:
        last = predicate()
        if last:
            return last
        page.wait_for_timeout(100)
    return last


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_shift_multiselect_copy_cut_paste_duplicate_color_delete_undo(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(tmp_path / "data")
    env["BDF_STUDIO_PORT"] = "8794"
    server = subprocess.Popen(
        [sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    base = "http://127.0.0.1:8794"
    try:
        wait_health(base)
        project = httpx.post(f"{base}/api/projects", json={"title": "Track Multiselect QA"}, headers=loopback_auth_headers()).json()
        lead = project["tracks"][0]
        httpx.post(f"{base}/api/projects/{project['id']}/tracks/{lead['id']}/notes", json={"start_ticks": 0, "duration_ticks": 240, "pitch": 60, "lyric": "", "velocity": 90}, headers=loopback_auth_headers())
        created = {}
        for name in ["Bravo", "Charlie", "Delta"]:
            created[name] = httpx.post(f"{base}/api/projects/{project['id']}/tracks", json={"name": name, "type": "vocal", "language": "zh"}, headers=loopback_auth_headers()).json()
        httpx.post(f"{base}/api/projects/{project['id']}/tracks/{created['Bravo']['id']}/notes", json={"start_ticks": 0, "duration_ticks": 240, "pitch": 64, "lyric": "", "velocity": 88}, headers=loopback_auth_headers())

        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            page = browser.new_page(viewport={"width": 1400, "height": 900})
            errors = []
            page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
            page.goto(base, wait_until="networkidle")
            page.wait_for_selector(".track-card")
            assert page.locator(".track-card").count() == 4

            page.locator(".track-card").nth(1).locator(".track-name").click()
            page.locator(".track-card").nth(3).locator(".track-name").click(modifiers=["Shift"])
            page.wait_for_timeout(250)
            assert page.locator(".track-card.multi-selected").count() == 3
            assert page.locator(".track-card.selected").count() == 1
            armed_cards = page.locator(".track-card", has=page.locator(".record-arm-dot"))
            assert armed_cards.count() == 1
            assert armed_cards.first.get_attribute("data-track-id") == created["Bravo"]["id"]
            ARTIFACTS.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(ARTIFACTS / "01_shift_range_selection.png"))

            # ACE arms only the first selected track for recording even though the shift-clicked
            # track is the primary editing selection. Bravo is non-empty and vocal, so R starts
            # MIDI capture directly rather than opening the empty-track choice or targeting Delta.
            page.keyboard.press("r")
            page.wait_for_timeout(500)
            assert page.locator(".record-choice-popover").count() == 0
            assert "MIDI" in page.locator(".record-toggle").inner_text()
            page.keyboard.press("r")
            page.wait_for_timeout(500)
            record_toggle = page.locator(".record-toggle")
            assert "active" not in (record_toggle.get_attribute("class") or "")
            assert record_toggle.get_attribute("aria-label") == "Record"
            assert page.locator(".play-button.playing").count() == 0

            page.locator(".track-card").nth(3).click(button="right")
            assert page.locator(".track-selection-count").inner_text() == "3 tracks selected"
            page.locator(".track-context-menu button", has_text="Copy 3 tracks").click()
            page.wait_for_timeout(250)
            def project_tracks():
                return httpx.get(f"{base}/api/projects/{project['id']}", headers=loopback_auth_headers()).json()["tracks"]

            page.locator(".track-card").first.click(button="right")
            page.locator(".track-context-menu button", has_text="Paste tracks below").click()
            _wait_until(page, lambda: len(project_tracks()) == 7)
            saved = httpx.get(f"{base}/api/projects/{project['id']}", headers=loopback_auth_headers()).json()
            assert len(saved["tracks"]) == 7
            assert [track["name"] for track in saved["tracks"][1:4]] == ["Bravo", "Charlie", "Delta"]
            assert [track["name"] for track in saved["tracks"][4:7]] == ["Bravo", "Charlie", "Delta"]
            pasted_ids = {track["id"] for track in saved["tracks"][1:4]}
            original_ids = {track["id"] for track in saved["tracks"][4:7]}
            assert pasted_ids.isdisjoint(original_ids)
            page.screenshot(path=str(ARTIFACTS / "02_pasted_tracks_below.png"))

            # Multi-duplicate preserves order as a contiguous copied block and assigns fresh nested ids.
            page.locator(".track-card").nth(1).locator(".track-name").click()
            page.locator(".track-card").nth(3).locator(".track-name").click(modifiers=["Shift"])
            page.locator(".track-card").nth(3).click(button="right")
            page.locator(".track-context-menu button", has_text="Duplicate 3 tracks").click()
            _wait_until(page, lambda: len(project_tracks()) == 10)
            saved = httpx.get(f"{base}/api/projects/{project['id']}", headers=loopback_auth_headers()).json()
            assert len(saved["tracks"]) == 10
            assert [track["name"] for track in saved["tracks"][4:7]] == ["Bravo copy", "Charlie copy", "Delta copy"]
            assert len({track["id"] for track in saved["tracks"]}) == 10

            # Group coloring is one undoable project transaction across all selected tracks.
            before_colors = [track["color"] for track in httpx.get(f"{base}/api/projects/{project['id']}", headers=loopback_auth_headers()).json()["tracks"][4:7]]
            page.locator(".track-card").nth(4).locator(".track-name").click()
            page.locator(".track-card").nth(6).locator(".track-name").click(modifiers=["Shift"])
            page.locator(".track-card").nth(6).click(button="right")
            page.locator(".track-color-swatch").nth(2).click()
            _wait_until(page, lambda: [track["color"] for track in project_tracks()[4:7]] == ["#e6a23c"] * 3)
            saved = httpx.get(f"{base}/api/projects/{project['id']}", headers=loopback_auth_headers()).json()
            assert [track["color"] for track in saved["tracks"][4:7]] == ["#e6a23c"] * 3
            page.keyboard.press("Control+z")
            _wait_until(page, lambda: [track["color"] for track in project_tracks()[4:7]] == before_colors)
            saved = httpx.get(f"{base}/api/projects/{project['id']}", headers=loopback_auth_headers()).json()
            assert [track["color"] for track in saved["tracks"][4:7]] == before_colors

            # Cut three selected tracks, paste them below the target, then verify both paste and cut undo cleanly.
            page.locator(".track-card").nth(1).locator(".track-name").click()
            page.locator(".track-card").nth(3).locator(".track-name").click(modifiers=["Shift"])
            page.locator(".track-card").nth(3).click(button="right")
            page.locator(".track-context-menu button", has_text="Cut 3 tracks").click()
            _wait_until(page, lambda: len(project_tracks()) == 7)
            saved = httpx.get(f"{base}/api/projects/{project['id']}", headers=loopback_auth_headers()).json()
            assert len(saved["tracks"]) == 7
            assert [track["name"] for track in saved["tracks"][:4]] == ["Lead Vocal", "Bravo copy", "Charlie copy", "Delta copy"]
            cut_names = [track["name"] for track in saved["tracks"][4:7]]
            assert cut_names == ["Bravo", "Charlie", "Delta"]

            page.locator(".track-card").nth(3).click(button="right")
            page.locator(".track-context-menu button", has_text="Paste tracks below").click()
            _wait_until(page, lambda: len(project_tracks()) == 10)
            saved = httpx.get(f"{base}/api/projects/{project['id']}", headers=loopback_auth_headers()).json()
            assert len(saved["tracks"]) == 10
            assert [track["name"] for track in saved["tracks"][4:7]] == ["Bravo", "Charlie", "Delta"]
            page.keyboard.press("Control+z")
            _wait_until(page, lambda: len(project_tracks()) == 7)
            assert len(httpx.get(f"{base}/api/projects/{project['id']}", headers=loopback_auth_headers()).json()["tracks"]) == 7
            page.keyboard.press("Control+z")
            _wait_until(page, lambda: len(project_tracks()) == 10)
            assert len(httpx.get(f"{base}/api/projects/{project['id']}", headers=loopback_auth_headers()).json()["tracks"]) == 10

            # Multi-delete is also one undo transaction.
            page.locator(".track-card").nth(4).locator(".track-name").click()
            page.locator(".track-card").nth(6).locator(".track-name").click(modifiers=["Shift"])
            page.locator(".track-card").nth(6).click(button="right")
            page.locator(".track-context-menu button", has_text="Delete 3 tracks").click()
            _wait_until(page, lambda: len(project_tracks()) == 7)
            assert len(httpx.get(f"{base}/api/projects/{project['id']}", headers=loopback_auth_headers()).json()["tracks"]) == 7
            page.keyboard.press("Control+z")
            _wait_until(page, lambda: len(project_tracks()) == 10)
            assert len(httpx.get(f"{base}/api/projects/{project['id']}", headers=loopback_auth_headers()).json()["tracks"]) == 10

            page.reload(wait_until="networkidle")
            page.wait_for_selector(".track-card")
            assert page.locator(".track-card").count() == 10
            page.screenshot(path=str(ARTIFACTS / "03_multiselect_final_reload.png"))
            assert errors == []
            browser.close()
    finally:
        server.kill()
        server.wait(timeout=5)
