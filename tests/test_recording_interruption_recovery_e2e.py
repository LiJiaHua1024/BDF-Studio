"""RECD-05 regression: input track interruption / recorder error must reset recording UI and allow immediate re-record without reload."""
from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
import wave
from pathlib import Path

import httpx
import numpy as np
import pytest

from tests.browser_utils import default_browser_executable, loopback_auth_headers

ROOT = Path(__file__).resolve().parent.parent


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _wait_health(base: str) -> None:
    deadline = time.time() + 15
    while time.time() < deadline:
        try:
            if httpx.get(f"{base}/api/health", timeout=0.5, headers=loopback_auth_headers()).status_code == 200:
                return
        except Exception:
            pass
        time.sleep(0.1)
    raise RuntimeError("server did not start")


def _wav_rms(path: Path) -> tuple[float, float, int]:
    with wave.open(str(path), "rb") as wav:
        channels = wav.getnchannels()
        rate = wav.getframerate()
        frames = wav.getnframes()
        width = wav.getsampwidth()
        raw = wav.readframes(frames)
    assert frames > 0 and rate > 0 and channels >= 1
    if width == 2:
        samples = np.frombuffer(raw, dtype="<i2").astype(np.float64) / 32768.0
    elif width == 4:
        samples = np.frombuffer(raw, dtype="<i4").astype(np.float64) / 2147483648.0
    else:
        samples = np.frombuffer(raw, dtype=np.uint8).astype(np.float64) / 128.0 - 1.0
    rms = float(np.sqrt(np.mean(np.square(samples)))) if samples.size else 0.0
    return rms, frames / rate, channels


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_recording_recovers_after_track_interruption_and_recorder_error(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path(os.environ.get("BDF_STUDIO_CHROME") or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")
    port = _free_port()
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(tmp_path / "data")
    env["BDF_STUDIO_PORT"] = str(port)
    env.pop("BDF_STUDIO_CI_SYNTH_FIXTURE", None)
    env.pop("BDF_STUDIO_CI_PLUGIN_FIXTURE", None)
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = f"http://127.0.0.1:{port}"
    try:
        _wait_health(base)
        project = httpx.post(f"{base}/api/projects", json={"title": "RECD-05 Recovery QA"}, headers=loopback_auth_headers()).json()
        project_id = project["id"]

        def clips() -> list[dict]:
            state = httpx.get(f"{base}/api/projects/{project_id}", timeout=15.0, headers=loopback_auth_headers()).json()
            return [clip for track in state["tracks"] for clip in track.get("clips", [])]

        def wait_for_clip(count: int, timeout: float = 15.0) -> dict:
            deadline = time.time() + timeout
            while time.time() < deadline:
                current = clips()
                if len(current) >= count:
                    return current[-1]
                time.sleep(0.15)
            raise AssertionError(f"recording did not create clip #{count}")

        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=[
                "--no-sandbox", "--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream",
                "--autoplay-policy=no-user-gesture-required", "--mute-audio",
            ])
            page = browser.new_page(viewport={"width": 1400, "height": 900}, locale="en-US")
            errors: list[str] = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.add_init_script("""
              window.localStorage.setItem('bdf_studio_ui_locale','en');
              window.localStorage.setItem('bdf_studio_first_run_template_welcome_dismissed','1');
              window.localStorage.setItem('bdf_studio_record_precount_bars','0');
              window.localStorage.setItem('bdf_studio_record_latency_comp_ms','0');
              window.__qaStreams = [];
              window.__qaRecorders = [];
              const originalGetUserMedia = navigator.mediaDevices.getUserMedia.bind(navigator.mediaDevices);
              navigator.mediaDevices.getUserMedia = async (...args) => {
                const stream = await originalGetUserMedia(...args);
                window.__qaStreams.push(stream);
                return stream;
              };
              const OriginalMediaRecorder = window.MediaRecorder;
              window.MediaRecorder = new Proxy(OriginalMediaRecorder, {
                construct(Target, args) {
                  const recorder = Reflect.construct(Target, args);
                  window.__qaRecorders.push(recorder);
                  return recorder;
                },
              });
            """)
            page.goto(base, wait_until="domcontentloaded")
            page.wait_for_selector(".record-toggle", timeout=15000)

            def start_recording():
                page.locator(".record-toggle").click()
                if page.locator(".record-choice-popover").count():
                    page.locator(".record-choice-popover button", has_text="Audio").click()
                page.wait_for_selector(".record-toggle.active", timeout=6000)

            def stop_recording():
                page.locator(".record-toggle").click()

            # 1) Track.stop() interruption while recording.
            start_recording()
            page.wait_for_timeout(450)
            stopped = page.evaluate("""() => {
              const stream = window.__qaStreams.at(-1);
              if (!stream) return 0;
              let count = 0;
              for (const track of stream.getTracks()) {
                if (track.readyState === 'live') { track.stop(); count += 1; }
              }
              return count;
            }""")
            assert stopped >= 1
            page.wait_for_timeout(1200)
            assert page.locator(".record-toggle.active").count() == 0, "record button stayed active after input track ended"
            alert = page.locator(".record-error")
            assert alert.count() == 1, "no record error surfaced after input track interruption"
            alert_text = alert.inner_text()
            assert "interrupted" in alert_text.lower() or "failed" in alert_text.lower(), alert_text
            assert len(clips()) == 0, "interrupted take should not silently import a partial clip"

            # 2) Without reloading, immediately record again and verify decodable non-silent WAV.
            start_recording()
            page.wait_for_timeout(1250)
            stop_recording()
            first_clip = wait_for_clip(1)
            first_path = Path(first_clip["path"])
            assert first_path.suffix.lower() == ".wav" and first_path.exists()
            rms, duration, channels = _wav_rms(first_path)
            assert 0.4 <= duration <= 4.0, duration
            assert rms > 1e-4, f"recovered recording is silent (rms={rms})"

            # 3) MediaRecorder error event also resets state and allows another recovery recording.
            page.wait_for_timeout(300)
            start_recording()
            page.wait_for_timeout(350)
            dispatched = page.evaluate("""() => {
              const recorder = window.__qaRecorders.at(-1);
              if (!recorder) return false;
              recorder.dispatchEvent(new Event('error'));
              return true;
            }""")
            assert dispatched
            page.wait_for_timeout(800)
            assert page.locator(".record-toggle.active").count() == 0, "record button stayed active after MediaRecorder error"
            assert page.locator(".record-error").count() == 1, "no record error surfaced after MediaRecorder error"

            start_recording()
            page.wait_for_timeout(1250)
            stop_recording()
            second_clip = wait_for_clip(2)
            second_path = Path(second_clip["path"])
            assert second_path.suffix.lower() == ".wav" and second_path.exists()
            rms2, duration2, _ = _wav_rms(second_path)
            assert 0.4 <= duration2 <= 4.0, duration2
            assert rms2 > 1e-4, f"second recovered recording is silent (rms={rms2})"
            assert errors == [], errors
            browser.close()
    finally:
        server.kill()
        server.wait(timeout=5)
