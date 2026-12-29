import os
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from tests.browser_utils import default_browser_executable, loopback_auth_headers

ROOT = Path(__file__).resolve().parent.parent
ARTIFACTS = ROOT / "artifacts/e2e_screenshots/recording_latency_estimate_qa"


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
def test_browser_recording_latency_auto_estimate_is_truthful_and_persistent(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(tmp_path / "data")
    env["BDF_STUDIO_PORT"] = "8827"
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = "http://127.0.0.1:8827"
    try:
        wait_health(base)
        project = httpx.post(f"{base}/api/projects", json={"title": "Latency Estimate QA"}, headers=loopback_auth_headers()).json()
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=[
                "--no-sandbox", "--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream", "--autoplay-policy=no-user-gesture-required", "--mute-audio",
            ])
            page = browser.new_page(viewport={"width": 1400, "height": 900})
            errors = []
            page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
            page.add_init_script("""
              window.localStorage.setItem('bdf_studio_current_project_id', {});
            """.format(__import__('json').dumps(project["id"])))
            page.goto(base, wait_until="networkidle")
            page.wait_for_selector(".play-button")
            page.wait_for_selector(".arrangement-view canvas")

            page.locator(".record-prefs-toggle").click()
            button = page.locator(".latency-estimate-button")
            assert button.inner_text() == "Auto-estimate"
            button.click()
            page.wait_for_function("document.querySelector('.latency-estimate-detail')?.textContent.includes('browser estimate')", timeout=5000)
            detail = page.locator(".latency-estimate-detail").inner_text()
            value = int(page.locator("input[aria-label='Recording latency compensation milliseconds']").input_value())
            stored = page.evaluate("window.localStorage.getItem('bdf_studio_record_latency_comp_ms')")
            info = page.evaluate("JSON.parse(window.localStorage.getItem('bdf_studio_record_latency_estimate'))")
            assert int(stored) == value == info["totalMs"]
            assert 5 <= value <= 80, (value, detail, info)
            assert abs(info["inputMs"] - 10.0) < 1.0, info
            assert info["outputMs"] > 1.0, info
            assert "baseLatency fallback" in detail or "outputLatency" in detail
            assert "Use Loopback Test for physical acoustic round-trip measurement" in page.locator(".recording-prefs-popover").inner_text()

            input_box = page.locator("input[aria-label='Recording latency compensation milliseconds']")
            input_box.fill("37")
            input_box.press("Enter")  # DraftNumberInput commits on Enter/blur
            page.wait_for_timeout(100)
            assert page.evaluate("window.localStorage.getItem('bdf_studio_record_latency_comp_ms')") == "37"
            page.reload(wait_until="networkidle")
            page.wait_for_selector(".arrangement-view canvas")
            page.locator(".record-prefs-toggle").click()
            assert page.locator("input[aria-label='Recording latency compensation milliseconds']").input_value() == "37"
            assert page.locator(".latency-estimate-detail").count() == 1, "last estimate detail should remain truthful history without overwriting manual edits"

            page.evaluate("""
              () => {
                const original = MediaStreamTrack.prototype.getSettings
                MediaStreamTrack.prototype.getSettings = function() {
                  const settings = original.call(this)
                  settings.latency = 0.6
                  return settings
                }
              }
            """)
            page.locator(".latency-estimate-button").click()
            page.wait_for_function("document.querySelector('.latency-estimate-detail')?.textContent.includes('clamped from')", timeout=5000)
            clamped_detail = page.locator(".latency-estimate-detail").inner_text()
            clamped_info = page.evaluate("JSON.parse(window.localStorage.getItem('bdf_studio_record_latency_estimate'))")
            assert page.locator("input[aria-label='Recording latency compensation milliseconds']").input_value() == "500"
            assert clamped_info["totalMs"] == 500
            assert clamped_info["clamped"] is True
            assert 610 <= clamped_info["unclampedMs"] <= 615, clamped_info
            expected_clamped_text = f"500ms applied, clamped from {clamped_info['unclampedMs']:.1f}ms"
            assert expected_clamped_text in clamped_detail, clamped_detail

            input_box.fill("37")

            input_box.press("Enter")  # DraftNumberInput commits on Enter/blur
            page.wait_for_timeout(100)
            page.evaluate("""
              () => {
                const original = MediaStreamTrack.prototype.getSettings
                MediaStreamTrack.prototype.getSettings = function() {
                  const settings = original.call(this)
                  delete settings.latency
                  return settings
                }
              }
            """)
            page.locator(".latency-estimate-button").click()
            page.wait_for_selector(".latency-estimate-error", timeout=5000)
            assert "did not expose input-device latency" in page.locator(".latency-estimate-error").inner_text()
            assert page.locator("input[aria-label='Recording latency compensation milliseconds']").input_value() == "37"
            assert page.evaluate("window.localStorage.getItem('bdf_studio_record_latency_comp_ms')") == "37"

            ARTIFACTS.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(ARTIFACTS / "01_latency_auto_estimate.png"))
            assert errors == []
            browser.close()
    finally:
        server.kill()
        server.wait(timeout=5)
