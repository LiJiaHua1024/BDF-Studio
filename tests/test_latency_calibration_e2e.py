import json
import os
import re
import socket
import subprocess
import sys
import time
import wave
from pathlib import Path

import httpx
import pytest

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


def make_silent_wave(path: Path, seconds: float = 5.0):
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(2)
        handle.setsampwidth(2)
        handle.setframerate(48000)
        handle.writeframes(b"\x00\x00\x00\x00" * int(48000 * seconds))


LOOPBACK_INIT = r"""
(() => {
  const OriginalAudioContext = window.AudioContext
  const originalConnect = AudioNode.prototype.connect
  const loopbacks = new WeakMap()
  class LoopbackAudioContext extends OriginalAudioContext {
    constructor(...args) {
      super(...args)
      const destination = this.createMediaStreamDestination()
      const delay = this.createDelay(1)
      delay.delayTime.value = 0.037
      delay.connect(destination)
      loopbacks.set(this, { delay, stream: destination.stream })
      window.__latestLoopback = loopbacks.get(this)
    }
  }
  window.AudioContext = LoopbackAudioContext
  AudioNode.prototype.connect = function(destination, ...args) {
    const result = originalConnect.call(this, destination, ...args)
    if (this instanceof MediaStreamAudioSourceNode && destination instanceof AudioDestinationNode) window.__micMonitored = true
    if (this instanceof AudioBufferSourceNode) {
      const loopback = loopbacks.get(this.context)
      if (loopback) {
        try { originalConnect.call(this, loopback.delay) } catch (error) { window.__loopbackConnectError = String(error) }
      }
    }
    return result
  }
  const originalGetUserMedia = navigator.mediaDevices.getUserMedia.bind(navigator.mediaDevices)
  navigator.mediaDevices.getUserMedia = async constraints => {
    window.__capturedAudioConstraints = constraints?.audio
    const loopback = window.__latestLoopback
    if (loopback) return new MediaStream(loopback.stream.getAudioTracks().map(track => track.clone()))
    return originalGetUserMedia(constraints)
  }
})()
"""


def measured_latency_ms(text: str) -> float:
    match = re.search(r"Measured roundtrip\s+(\d+(?:\.\d+)?) ms", text)
    assert match, text
    return float(match.group(1))


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_acoustic_latency_calibration_wizard_loopback_silence_and_chinese_browser(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    silent_capture = tmp_path / "silent-capture.wav"
    make_silent_wave(silent_capture)
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(tmp_path / "data")
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    env["BDF_STUDIO_PORT"] = str(port)
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = f"http://127.0.0.1:{port}"
    errors: list[str] = []

    def attach_error_probes(page, label: str):
        page.on("console", lambda message: errors.append(f"{label} console: {message.text}") if message.type == "error" else None)
        page.on("pageerror", lambda error: errors.append(f"{label} pageerror: {error}"))
        page.on(
            "requestfailed",
            lambda request: errors.append(f"{label} request failed: {request.url}")
            if "ERR_ABORTED" not in str(request.failure or "").upper() and "/api/events" not in request.url
            else None,
        )

    def open_prefs(page):
        if page.locator(".recording-prefs-popover").count() == 0:
            page.locator(".record-prefs-toggle").dispatch_event("click")
        page.wait_for_selector(".recording-prefs-popover", timeout=3000)

    def open_wizard(page):
        open_prefs(page)
        page.locator(".latency-calibration-button").click()
        page.wait_for_selector(".latency-calibration-modal", timeout=3000)
        return page.locator(".latency-calibration-modal")

    try:
        wait_health(base)
        project = httpx.post(f"{base}/api/projects", json={"title": "Latency Calibration QA"}, headers=loopback_auth_headers()).json()
        project_id = project["id"]
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=[
                "--no-sandbox",
                "--use-fake-device-for-media-stream",
                "--use-fake-ui-for-media-stream",
                f"--use-file-for-fake-audio-capture={silent_capture}", "--mute-audio",
            ])

            context = browser.new_context(viewport={"width": 1400, "height": 900}, locale="en-US")
            context.add_init_script(LOOPBACK_INIT)
            context.add_init_script(f"""
              window.localStorage.setItem('bdf_studio_record_latency_comp_ms', '37')
              window.localStorage.setItem('bdf_studio_current_project_id', {json.dumps(project_id)})
            """)
            page = context.new_page()
            attach_error_probes(page, "loopback")
            page.goto(base + "/?qa=m34-latency-loopback", wait_until="networkidle")
            page.wait_for_selector(".arrangement-view canvas", timeout=7000)

            modal = open_wizard(page)
            # Stage 4A rewrote the preparation copy: the monitoring-path card is now "Use your recording
            # playback path" and the raw-capture promise is a "Raw audio" chip (constraints asserted below).
            prepare_text = modal.inner_text()
            assert "Use your recording playback path" in prepare_text
            assert "Keep speakers unmuted" in prepare_text
            assert "Raw audio" in prepare_text
            modal.get_by_role("button", name="Cancel", exact=True).click()
            page.wait_for_timeout(150)
            assert page.locator(".latency-calibration-modal").count() == 0
            assert page.evaluate("window.localStorage.getItem('bdf_studio_record_latency_comp_ms')") == "37"

            modal = open_wizard(page)
            modal.get_by_role("button", name="Start measurement", exact=True).click()
            page.wait_for_selector(".latency-calibration-measuring", timeout=2500)
            modal.get_by_role("button", name="Cancel measurement", exact=True).click()
            page.wait_for_selector(".latency-calibration-prepare", timeout=2500)
            assert page.evaluate("window.localStorage.getItem('bdf_studio_record_latency_comp_ms')") == "37"

            undo_depth_before = int(page.locator('[data-testid="undo-button"]').get_attribute("data-undo-depth") or "0")
            project_before = httpx.get(f"{base}/api/projects/{project_id}", timeout=3, headers=loopback_auth_headers()).json()
            modal.get_by_role("button", name="Start measurement", exact=True).click()
            page.wait_for_selector(".latency-calibration-result", timeout=8000)
            result_text = modal.inner_text()
            measured = measured_latency_ms(result_text)
            assert 15 <= measured <= 150, result_text
            assert "High confidence" in result_text, result_text
            assert "Signal clarity" in result_text  # renamed from "Correlation SNR" in Stage 4A
            assert page.evaluate("window.__loopbackConnectError") is None
            assert page.evaluate("window.__micMonitored === true") is False, "calibration input must never be audibly monitored"
            constraints = page.evaluate("window.__capturedAudioConstraints")
            assert constraints["echoCancellation"] is False
            assert constraints["noiseSuppression"] is False
            assert constraints["autoGainControl"] is False
            assert page.evaluate("window.localStorage.getItem('bdf_studio_record_latency_comp_ms')") == "37"
            apply_button = modal.get_by_role("button", name="Apply compensation", exact=True)
            assert apply_button.is_enabled()
            apply_button.click()
            page.wait_for_selector(".latency-calibration-success", timeout=2000)
            modal.get_by_role("button", name="Close", exact=True).click()

            applied_match = re.search(r"Applied precision\s+(\d+)\s*ms", result_text)
            assert applied_match is not None, result_text
            applied = applied_match.group(1)
            assert abs(int(applied) - measured) <= 0.55, (applied, measured, result_text)
            assert page.evaluate("window.localStorage.getItem('bdf_studio_record_latency_comp_ms')") == applied
            stored = page.evaluate("JSON.parse(window.localStorage.getItem('bdf_studio_record_latency_acoustic_measurement'))")
            assert stored["appliedMs"] == int(applied)
            assert stored["quality"] == "high"
            assert stored["confidence"] >= 70
            assert int(page.locator('[data-testid="undo-button"]').get_attribute("data-undo-depth") or "0") == undo_depth_before
            assert httpx.get(f"{base}/api/projects/{project_id}", timeout=3, headers=loopback_auth_headers()).json() == project_before

            open_prefs(page)
            assert page.locator("input[aria-label='Recording latency compensation milliseconds']").input_value() == applied
            assert "Last acoustic measurement" in page.locator(".latency-acoustic-detail").inner_text()

            silent_context = browser.new_context(viewport={"width": 1400, "height": 900}, locale="en-US")
            silent_context.add_init_script(f"""
              window.localStorage.setItem('bdf_studio_record_latency_comp_ms', '37')
              window.localStorage.setItem('bdf_studio_current_project_id', {json.dumps(project_id)})
            """)
            silent = silent_context.new_page()
            attach_error_probes(silent, "silent")
            silent.goto(base + "/?qa=m34-latency-silent", wait_until="networkidle")
            silent.wait_for_selector(".arrangement-view canvas", timeout=7000)
            silent_modal = open_wizard(silent)
            silent_modal.get_by_role("button", name="Start measurement", exact=True).click()
            silent.wait_for_selector(".latency-calibration-result", timeout=8000)
            silent_text = silent_modal.inner_text()
            assert "No usable calibration signal" in silent_text, silent_text
            assert re.search(r"Measured roundtrip\s+—", silent_text), silent_text
            assert re.search(r"Applied precision\s+—", silent_text), silent_text
            assert not silent_modal.get_by_role("button", name="Apply compensation", exact=True).is_enabled()
            silent_modal.get_by_role("button", name="Close", exact=True).click()
            open_prefs(silent)
            assert silent.locator("input[aria-label='Recording latency compensation milliseconds']").input_value() == "37"
            assert silent.evaluate("window.localStorage.getItem('bdf_studio_record_latency_comp_ms')") == "37"

            zh = silent_context.new_page()
            attach_error_probes(zh, "zh")
            zh.set_viewport_size({"width": 390, "height": 760})
            zh.goto(base + "/?qa=m34-latency-zh&lang=zh-CN", wait_until="networkidle")
            zh.wait_for_selector(".arrangement-view canvas", timeout=7000)
            zh_modal = open_wizard(zh)
            zh_text = zh_modal.inner_text()
            assert "声学延迟校准" in zh_text
            assert "开始测量" in zh_text
            assert "音箱" in zh_text
            assert zh.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth") == 0
            box = zh_modal.bounding_box()
            assert box and box["width"] <= 390

            zh.close()
            silent.close()
            silent_context.close()
            page.close()
            context.close()
            browser.close()

            serious = [item for item in errors if "favicon" not in item.lower()]
            assert not serious, "\n".join(serious)
    finally:
        server.terminate()
        try:
            server.wait(timeout=5)
        except subprocess.TimeoutExpired:
            server.kill()
