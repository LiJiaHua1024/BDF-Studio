import json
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
ARTIFACTS = ROOT / "artifacts/e2e_screenshots/audio_input_channel_qa"


def wait_health(base: str):
    deadline = time.time() + 10
    while time.time() < deadline:
        try:
            if httpx.get(f"{base}/api/health", timeout=0.5, headers=loopback_auth_headers()).status_code == 200:
                return
        except Exception:
            time.sleep(0.1)
    raise RuntimeError("server did not start")


def make_dual_channel_wave(path: Path):
    subprocess.run([
        "ffmpeg", "-y", "-v", "error",
        "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=8",
        "-f", "lavfi", "-i", "sine=frequency=880:sample_rate=48000:duration=8",
        "-filter_complex", "[0:a][1:a]amerge=inputs=2[a]", "-map", "[a]",
        "-ac", "2", "-c:a", "pcm_s16le", str(path),
    ], check=True, capture_output=True)


def pcm(path: str):
    with wave.open(path, "rb") as handle:
        channels = handle.getnchannels()
        rate = handle.getframerate()
        frames = handle.getnframes()
        data = np.frombuffer(handle.readframes(frames), dtype=np.int16).astype(np.float32) / 32768.0
    return data.reshape(-1, channels), rate


def dominant_hz(samples: np.ndarray, rate: int) -> float:
    mono = samples.mean(axis=1) if samples.ndim > 1 else samples
    mono = mono[int(rate * 0.15):]
    if len(monotone := mono) < rate // 4:
        raise AssertionError("recording too short for frequency analysis")
    windowed = monotone * np.hanning(len(monotone))
    spectrum = np.abs(np.fft.rfft(windowed))
    frequencies = np.fft.rfftfreq(len(monotone), 1 / rate)
    band = (frequencies > 200) & (frequencies < 1200)
    return float(frequencies[band][np.argmax(spectrum[band])])


def bin_power(samples: np.ndarray, rate: int, target: float) -> float:
    mono = samples.mean(axis=1)
    mono = mono[int(rate * 0.15):]
    windowed = mono * np.hanning(len(mono))
    spectrum = np.abs(np.fft.rfft(windowed))
    frequencies = np.fft.rfftfreq(len(mono), 1 / rate)
    mask = np.abs(frequencies - target) < 25
    return float(np.max(spectrum[mask]))


def open_input_popover(page, track_id: str):
    if page.locator(f'.mixer-strip[data-track-id="{track_id}"] .channel-io-popover').count() == 0:
        page.locator(f'.mixer-strip[data-track-id="{track_id}"] .channel-io-btn').click()
    page.locator(f'.mixer-strip[data-track-id="{track_id}"] .channel-io-popover').wait_for()


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_audio_input_channel_routing_recording_and_monitoring(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")
    fake = tmp_path / "fake-mic-dual.wav"
    make_dual_channel_wave(fake)
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(tmp_path / "data")
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    env["BDF_STUDIO_PORT"] = str(port)
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = f"http://127.0.0.1:{port}"
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    try:
        wait_health(base)
        project = httpx.post(f"{base}/api/projects", json={"title": "Audio Input Channel QA"}, headers=loopback_auth_headers()).json()
        project_id = project["id"]
        project["tracks"][0]["id"]
        audio_track = httpx.post(f"{base}/api/projects/{project_id}/tracks", json={"name": "Input QA Audio", "type": "audio"}, headers=loopback_auth_headers()).json()
        track_id = audio_track["id"]

        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=[
                "--no-sandbox", "--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream",
                f"--use-file-for-fake-audio-capture={fake}", "--autoplay-policy=no-user-gesture-required", "--mute-audio",
            ])
            page = browser.new_page(viewport={"width": 1400, "height": 900}, locale="en-US")
            console_errors = []
            failed_responses = []
            page.on("console", lambda message: console_errors.append(message.text) if message.type == "error" else None)
            page.on("response", lambda response: failed_responses.append(f"{response.status} {response.url}") if response.status >= 400 else None)
            page.add_init_script("""
              window.localStorage.setItem('bdf_studio_record_precount_bars','0')
              window.localStorage.setItem('bdf_studio_record_latency_comp_ms','0')
              window.__connectLog = []
              const originalConnect = AudioNode.prototype.connect
              AudioNode.prototype.connect = function(destination, output, input) {
                window.__connectLog.push({ source: this.constructor?.name || 'node', destination: destination?.constructor?.name || 'destination', output, input })
                return originalConnect.apply(this, arguments)
              }
            """)
            page.goto(base + "?audiochannelqa=1", wait_until="networkidle")
            page.wait_for_selector(".track-card")
            if page.locator(".mixer-panel").count() == 0:
                page.locator(".mixer-toggle").click()
            page.wait_for_selector(".mixer-panel")
            page.locator(".track-card").nth(1).click()
            # Stage 4A moved audio device/channel settings into a per-strip "Input" popover.
            lead_strip = page.locator(".mixer-strip", has_text="Lead Vocal").first
            if lead_strip.locator(".channel-io-btn").count():
                lead_strip.locator(".channel-io-btn").click()
                page.wait_for_selector(".channel-io-popover")
            assert page.get_by_label("Lead Vocal audio input channel").count() == 0
            open_input_popover(page, track_id)
            channel_input = page.get_by_label("Input QA Audio audio input channel")
            channel_input.wait_for()

            channel_input.fill("1")

            channel_input.press("Enter")  # DraftNumberInput commits on Enter/blur
            page.wait_for_timeout(850)
            saved = httpx.get(f"{base}/api/projects/{project_id}", headers=loopback_auth_headers()).json()
            assert saved["metadata"]["audio_input_channels"][track_id] == 1
            page.locator('button[aria-label="Undo"]').click()
            page.wait_for_timeout(700)
            saved = httpx.get(f"{base}/api/projects/{project_id}", headers=loopback_auth_headers()).json()
            assert track_id not in (saved.get("metadata") or {}).get("audio_input_channels", {})
            page.locator('button[aria-label="Redo"]').click()
            page.wait_for_timeout(700)
            saved = httpx.get(f"{base}/api/projects/{project_id}", headers=loopback_auth_headers()).json()
            assert saved["metadata"]["audio_input_channels"][track_id] == 1
            page.reload(wait_until="networkidle")
            if page.locator(".mixer-panel").count() == 0:
                page.locator(".mixer-toggle").click()
            page.locator(".track-card").nth(1).click()
            open_input_popover(page, track_id)
            assert page.get_by_label("Input QA Audio audio input channel").input_value() == "1"
            page.screenshot(path=str(ARTIFACTS / "01_channel_persistence.png"))

            def wait_clip_count(count):
                deadline = time.time() + 10
                while time.time() < deadline:
                    payload = httpx.get(f"{base}/api/projects/{project_id}", headers=loopback_auth_headers()).json()
                    track = next(item for item in payload["tracks"] if item["id"] == track_id)
                    if len(track.get("clips", [])) >= count:
                        return track["clips"]
                    time.sleep(0.2)
                raise AssertionError(f"expected {count} clips")

            def record_once(index):
                before = len(wait_clip_count(index - 1)) if index > 1 else 0
                page.locator(".record-toggle").click()
                if page.locator(".record-choice-popover").count():
                    page.locator(".record-choice-popover button", has_text="Audio").click()
                page.wait_for_selector(".record-toggle.active", timeout=5000)
                page.wait_for_timeout(1050)
                page.locator(".record-toggle").click()
                clips = wait_clip_count(before + 1)
                return clips[-1]

            first = record_once(1)
            first_pcm, first_rate = pcm(first["path"])
            assert first_pcm.shape[1] == 1
            first_hz = dominant_hz(first_pcm, first_rate)
            assert abs(first_hz - 440) < 30, first_hz

            channel_input.fill("2")

            channel_input.press("Enter")  # DraftNumberInput commits on Enter/blur
            page.wait_for_timeout(850)
            second = record_once(2)
            second_pcm, second_rate = pcm(second["path"])
            assert second_pcm.shape[1] == 1
            second_hz = dominant_hz(second_pcm, second_rate)
            assert abs(second_hz - 880) < 40, second_hz
            assert abs(second_hz - first_hz) > 300

            channel_input.fill("")

            channel_input.press("Enter")  # DraftNumberInput commits on Enter/blur
            page.wait_for_timeout(850)
            auto = record_once(3)
            auto_pcm, auto_rate = pcm(auto["path"])
            assert bin_power(auto_pcm, auto_rate, 440) > bin_power(auto_pcm, auto_rate, 1200)
            assert bin_power(auto_pcm, auto_rate, 880) > bin_power(auto_pcm, auto_rate, 1200)

            # Input monitoring uses the same real channel-splitting path. The connect log
            # verifies exact splitter output indexes rather than inferring behavior.
            channel_input.fill("2")
            channel_input.press("Enter")  # DraftNumberInput commits on Enter/blur
            page.wait_for_timeout(850)
            # Stage 4A replaced the "In" text button with a headphones icon button labelled "<track> input monitor".
            monitor_button = page.get_by_label("Input QA Audio input monitor", exact=True)
            monitor_button.click()
            page.wait_for_timeout(1100)
            logs = page.evaluate("() => window.__connectLog")
            assert any(item["source"] == "ChannelSplitterNode" and item["destination"] == "ChannelMergerNode" and item["output"] == 1 and item["input"] == 0 for item in logs), logs[-20:]
            monitor_button.click()
            page.wait_for_timeout(400)

            channel_input.fill("3")

            channel_input.press("Enter")  # DraftNumberInput commits on Enter/blur
            page.wait_for_timeout(850)
            monitor_button.click()
            page.wait_for_selector(".mixer-monitor-error", timeout=5000)
            assert "Input channel 3 is unavailable" in page.locator(".mixer-monitor-error").inner_text()
            assert "active" not in (monitor_button.get_attribute("class") or "")
            clip_count = len(httpx.get(f"{base}/api/projects/{project_id}", headers=loopback_auth_headers()).json()["tracks"][-1]["clips"])
            page.locator(".record-toggle").click()
            page.wait_for_timeout(1400)
            assert "Input channel 3 is unavailable" in page.locator(".record-toggle").inner_text() or page.locator(".record-toggle").evaluate("el => el.title").find("Input channel 3") >= 0
            after = httpx.get(f"{base}/api/projects/{project_id}", headers=loopback_auth_headers()).json()
            track = next(item for item in after["tracks"] if item["id"] == track_id)
            assert len(track["clips"]) == clip_count
            page.screenshot(path=str(ARTIFACTS / "02_unavailable_channel.png"))

            page.set_viewport_size({"width": 900, "height": 800})
            page.wait_for_timeout(300)
            overflow = page.locator(".mixer-panel").evaluate("el => el.scrollWidth - el.clientWidth")
            assert overflow <= 1
            page.screenshot(path=str(ARTIFACTS / "03_narrow_layout.png"))

            results = {
                "first_hz": first_hz,
                "second_hz": second_hz,
                "auto_440_power": bin_power(auto_pcm, auto_rate, 440),
                "auto_880_power": bin_power(auto_pcm, auto_rate, 880),
                "console_errors": console_errors,
                "failed_responses": failed_responses,
                "narrow_overflow": overflow,
            }
            (ARTIFACTS / "results.json").write_text(json.dumps(results, indent=2), encoding="utf-8")
            assert console_errors == []
            assert failed_responses == []
            browser.close()
    finally:
        server.kill()
        server.wait(timeout=5)
