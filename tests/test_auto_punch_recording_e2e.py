import os
import subprocess
import sys
import time
import wave
from pathlib import Path

import httpx
import pytest

from tests.browser_utils import default_browser_executable, loopback_auth_headers

ROOT = Path(__file__).resolve().parent.parent
ARTIFACTS = ROOT / "artifacts/e2e_screenshots/auto_punch_recording_qa"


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
def test_auto_punch_crops_loop_range_and_punch_out_leaves_playback_running(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(tmp_path / "data")
    env["BDF_STUDIO_PORT"] = "8804"
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = "http://127.0.0.1:8804"
    try:
        wait_health(base)
        project = httpx.post(f"{base}/api/projects", json={"title": "Auto Punch QA"}, headers=loopback_auth_headers()).json()
        project["metadata"] = {"playback_loop": {"start": 1920, "end": 3840, "enabled": True}}
        response = httpx.put(f"{base}/api/projects/{project['id']}", json=project, headers=loopback_auth_headers())
        assert response.status_code == 200, response.text
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=[
                "--no-sandbox", "--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream", "--autoplay-policy=no-user-gesture-required", "--mute-audio",
            ])
            page = browser.new_page(viewport={"width": 1400, "height": 900}, locale="en-US")
            errors = []
            page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
            page.add_init_script("""
              window.localStorage.setItem('bdf_studio_record_precount_bars','0');
              window.localStorage.setItem('bdf_studio_record_latency_comp_ms','0');
              window.localStorage.setItem('bdf_studio_record_auto_punch','on');
            """)
            page.goto(base, wait_until="networkidle")
            page.wait_for_selector(".play-button")

            def transport_seconds():
                text = page.locator(".position-readout span").inner_text()
                minutes, seconds = text.split(":")
                return int(minutes) * 60 + float(seconds)

            def saved():
                return httpx.get(f"{base}/api/projects/{project['id']}", timeout=15.0, headers=loopback_auth_headers()).json()

            page.locator(".record-prefs-toggle").click()
            assert page.locator("input[aria-label='Automatic punch recording']").is_checked()
            page.mouse.click(10, 10)
            page.wait_for_timeout(150)
            assert page.locator(".recording-prefs-backdrop").count() == 0

            page.keyboard.press("r")
            page.wait_for_selector(".record-choice-popover")
            page.locator(".record-choice-popover button", has_text="Audio").click()
            page.wait_for_selector(".record-toggle.active", timeout=5000)

            deadline = time.time() + 7
            while time.time() < deadline and page.locator(".record-toggle.active").count():
                page.wait_for_timeout(100)
            assert page.locator(".record-toggle.active").count() == 0, "automatic punch-out did not stop capture"
            transport_seconds()
            assert page.locator(".play-button.playing").count() == 1, "punch-out incorrectly stopped playback"
            page.wait_for_timeout(700)
            assert page.locator(".play-button.playing").count() == 1, "playback did not continue after punch-out"
            continued_position = transport_seconds()
            page.wait_for_timeout(250)
            assert abs(transport_seconds() - continued_position) > 0.05, "looped playback position did not keep moving after punch-out"

            deadline = time.time() + 20
            clip = None
            while time.time() < deadline and clip is None:
                for track in saved()["tracks"]:
                    if track["clips"]:
                        clip = track["clips"][0]
                        break
                if clip is None:
                    time.sleep(0.2)
            if clip is None:
                record_err = page.locator(".record-error").get_attribute("title") if page.locator(".record-error").count() else None
                rec_title = page.locator(".record-toggle").get_attribute("title") if page.locator(".record-toggle").count() else None
                raise AssertionError(
                    f"automatic punch recording did not import an arrangement clip "
                    f"(record_error={record_err!r}, rec_title={rec_title!r}, console_errors={errors!r})"
                )
            assert clip["start_ticks"] == 1920
            assert clip["path"].lower().endswith(".wav")
            clip_path = Path(clip["path"])
            assert clip_path.exists()
            with wave.open(str(clip_path), "rb") as wav:
                duration = wav.getnframes() / wav.getframerate()
                assert wav.getnchannels() >= 1
            assert 1.75 <= duration <= 2.25, duration

            page.locator("button[title='Stop']").click()
            page.wait_for_timeout(250)
            page.keyboard.press("r")
            page.wait_for_selector(".record-toggle.active", timeout=5000)
            page.wait_for_timeout(650)
            page.keyboard.press("r")
            page.wait_for_timeout(300)
            assert page.locator(".record-toggle.active").count() == 0
            assert page.locator(".play-button.playing").count() == 0, "manual stop must still stop capture and playback together"

            ARTIFACTS.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(ARTIFACTS / "01_auto_punch_recording.png"))
            assert errors == []
            browser.close()
    finally:
        server.kill()
        server.wait(timeout=5)
