import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from tests.browser_utils import default_browser_executable, loopback_auth_headers

ROOT = Path(__file__).resolve().parent.parent
ARTIFACTS = ROOT / "artifacts" / "e2e_screenshots" / "m52_midi_clock"


def wait_health(base: str):
    deadline = time.time() + 12
    while time.time() < deadline:
        try:
            if httpx.get(f"{base}/api/health", timeout=0.5, headers=loopback_auth_headers()).status_code == 200:
                return
        except Exception:
            time.sleep(0.1)
    raise RuntimeError("server did not start")


def wait_for(predicate, timeout=8.0, interval=0.1, message="condition timed out"):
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


def read_position(page):
    text = page.locator(".position-readout strong").inner_text()
    bar, beat, subdivision = [int(part) for part in text.split(".")]
    return (bar - 1) * 1920 + (beat - 1) * 480 + (subdivision - 1) * 120


def emit_midi(page, *message):
    page.evaluate(
        """bytes => {
          if (!window.__emitFakeMidi) throw new Error('fake MIDI emitter missing')
          window.__emitFakeMidi(bytes)
        }""",
        list(message),
    )


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_m52_midi_clock_start_spp_tempo_correction_and_stop(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(tmp_path / "data")
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    env["BDF_STUDIO_PORT"] = str(port)
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    stdout = open(ARTIFACTS / f"server-{port}.stdout.log", "w")
    stderr = open(ARTIFACTS / f"server-{port}.stderr.log", "w")
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=stdout, stderr=stderr)
    base = f"http://127.0.0.1:{port}"
    try:
        wait_health(base)
        project = httpx.post(f"{base}/api/projects", json={"title": "M5.2 MIDI Clock QA"}, headers=loopback_auth_headers()).json()
        initial_tempo_map = project.get("tempo_map")
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--autoplay-policy=no-user-gesture-required", "--mute-audio"])
            try:
                page = browser.new_page(viewport={"width": 1320, "height": 850})
                console_errors = []
                page.on("console", lambda message: console_errors.append(message.text) if message.type == "error" else None)
                page.add_init_script(
                    """
                    (() => {
                      const input = { id: 'fake-clock', name: 'Fake External Clock', type: 'input', onmidimessage: null }
                      window.__fakeMidiInput = input
                      window.__emitFakeMidi = (bytes, receivedTime) => input.onmidimessage && input.onmidimessage({ data: new Uint8Array(bytes), receivedTime: receivedTime ?? performance.now() })
                      window.__startFakeClock = bpm => {
                        window.__stopFakeClock && window.__stopFakeClock()
                        const interval = 60000 / (24 * bpm)
                        let stamp = performance.now()
                        window.__fakeClockTimer = window.setInterval(() => {
                          stamp += interval
                          window.__emitFakeMidi([0xf8], stamp)
                        }, interval)
                      }
                      window.__stopFakeClock = () => {
                        if (window.__fakeClockTimer) window.clearInterval(window.__fakeClockTimer)
                        window.__fakeClockTimer = null
                      }
                      const access = {
                        inputs: new Map(),
                        outputs: new Map(),
                        onstatechange: null,
                        sysexEnabled: false,
                      }
                      window.__connectFakeMidiInput = () => {
                        access.inputs.set(input.id, input)
                        if (access.onstatechange) access.onstatechange({ type: 'statechange' })
                      }
                      navigator.requestMIDIAccess = () => Promise.resolve(access)
                    })()
                    """
                )
                page.goto(f"{base}/?m52-clock={time.time()}", wait_until="networkidle")
                page.wait_for_selector(".arrangement-view canvas", timeout=7000)

                page.get_by_test_id("midi-clock-control").click()
                page.wait_for_selector(".midi-clock-popover", timeout=4000)
                assert "No MIDI inputs are currently visible" in page.locator(".midi-clock-popover").inner_text()
                assert "normal BDF Studio playback remains unaffected" in page.locator(".midi-clock-popover").inner_text()
                page.evaluate("() => window.__connectFakeMidiInput()")
                page.get_by_test_id("midi-clock-enabled-toggle").check()
                page.get_by_test_id("midi-clock-input-select").select_option("fake-clock")
                assert "Any input" in page.get_by_test_id("midi-clock-input-select").inner_text()
                assert "Fake External Clock" in page.get_by_test_id("midi-clock-input-select").inner_text()

                # MIDI Start is song-start even when the local transport was parked
                # elsewhere: it must seek to zero before playback begins. Close the
                # transport popover first because its click-dismiss backdrop intentionally
                # covers the arrangement while open.
                page.locator(".recording-prefs-backdrop").click()
                page.wait_for_selector(".midi-clock-popover", state="detached", timeout=3000)
                page.locator(".arrangement-view canvas").first.click(position={"x": 520, "y": 6})
                parked_position = read_position(page)
                assert parked_position > 0
                emit_midi(page, 0xFA)
                page.wait_for_timeout(180)
                assert read_position(page) < max(240, parked_position // 2), "MIDI Start did not seek playback back to song start"
                emit_midi(page, 0xFC)
                page.wait_for_timeout(180)

                # A slower external 90 BPM clock must not rewrite the 120 BPM project;
                # it pulls playback back through explicit bounded corrective seeks.
                page.evaluate("() => window.__startFakeClock(90)")
                page.wait_for_timeout(350)
                emit_midi(page, 0xFA)
                status = wait_for(
                    lambda: (lambda value: value if value and value.get("running") and value.get("corrections", 0) >= 1 else None)(page.evaluate("() => window.__bdfStudioMidiClockStatus")),
                    timeout=6,
                    message="MIDI clock corrective seek never occurred",
                )
                assert status["estimatedBpm"] == pytest.approx(90, abs=8)
                assert 1 <= status["corrections"] <= 2
                corrected_position = read_position(page)
                assert corrected_position < 1400, f"90 BPM clock did not pull 120 BPM playback back enough: {corrected_position}"
                assert page.locator(".play-button.playing").count() == 1

                page.evaluate("() => window.__stopFakeClock()")
                pre_stop_position = read_position(page)
                emit_midi(page, 0xFC)
                page.wait_for_timeout(250)
                assert page.locator(".play-button.playing").count() == 0
                stopped_position = read_position(page)
                assert abs(stopped_position - pre_stop_position) < 180, f"MIDI Stop rewound instead of pausing at the current position: {pre_stop_position} -> {stopped_position}"
                page.wait_for_timeout(350)
                assert abs(read_position(page) - stopped_position) < 120
                stopped_status = page.evaluate("() => window.__bdfStudioMidiClockStatus")
                assert stopped_status["running"] is False
                assert stopped_status["clockDriven"] is False

                # Continue resumes from the stopped external-song position instead of
                # rewinding to song start or rewriting the project tempo.
                emit_midi(page, 0xFB)
                page.wait_for_timeout(280)
                continued_position = read_position(page)
                assert continued_position > stopped_position, f"MIDI Continue did not resume forward from {stopped_position}: {continued_position}"
                emit_midi(page, 0xFC)
                page.wait_for_timeout(180)

                # Song Position Pointer is a real MIDI beat count: 16 sixteenth-note
                # beats equals four quarter notes (1920 ticks at the default 480 PPQ).
                emit_midi(page, 0xF2, 16, 0)
                emit_midi(page, 0xFA)
                page.wait_for_timeout(250)
                spp_position = read_position(page)
                assert spp_position >= 1760, f"SPP+Start did not immediately anchor near tick 1920: {spp_position}"
                wait_for(lambda: read_position(page) >= 1900, timeout=3, message="SPP-anchored playback never reached the expected position")
                emit_midi(page, 0xFC)
                page.wait_for_timeout(220)

                persisted = httpx.get(f"{base}/api/projects/{project['id']}", timeout=2, headers=loopback_auth_headers()).json()
                assert persisted["bpm"] == 120
                assert persisted.get("tempo_map") == initial_tempo_map
                final_status = page.evaluate("() => window.__bdfStudioMidiClockStatus")
                assert final_status["corrections"] >= 1
                page.get_by_test_id("midi-clock-control").click()
                page.wait_for_selector(".midi-clock-popover", timeout=3000)
                assert "corrective seek" in page.get_by_test_id("midi-clock-status").inner_text()
                page.screenshot(path=str(ARTIFACTS / "m52-midi-clock-following.png"), full_page=True)
                assert not [message for message in console_errors if "Deprecation" not in message]
            finally:
                browser.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=5)
        except subprocess.TimeoutExpired:
            server.kill()
        stdout.close()
        stderr.close()
