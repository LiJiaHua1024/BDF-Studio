import json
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
ARTIFACTS = ROOT / "artifacts/e2e_screenshots/midi_input_routing_qa"


def open_midi_input_popover(page, track_name: str):
    """Stage 4A moved the MIDI connect button and input selectors into each strip's "Input" popover."""
    strip = page.locator(f'.mixer-strip:has(button[aria-label$="{track_name} output routing"])')
    if strip.locator(".channel-io-popover").count() == 0:
        strip.locator(".channel-io-btn").click()
    strip.locator(".channel-io-popover").wait_for(timeout=3000)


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
def test_midi_input_device_channel_routing_and_recording(tmp_path):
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
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = f"http://127.0.0.1:{port}"
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    try:
        wait_health(base)
        project = httpx.post(f"{base}/api/projects", json={"title": "MIDI Routing QA"}, headers=loopback_auth_headers()).json()
        project_id = project["id"]
        track_id = project["tracks"][0]["id"]
        httpx.post(f"{base}/api/projects/{project_id}/tracks/{track_id}/notes", json={"start_ticks": 9600, "duration_ticks": 240, "pitch": 60, "lyric": "", "velocity": 90}, headers=loopback_auth_headers()).raise_for_status()
        # The generic track patch atom validates and persists the same routing used by UI/CLI/MCP.
        patched = httpx.patch(f"{base}/api/projects/{project_id}/tracks/{track_id}", json={"midi_input_channel": 2}, headers=loopback_auth_headers())
        assert patched.status_code == 200
        assert httpx.patch(f"{base}/api/projects/{project_id}/tracks/{track_id}", json={"midi_input_channel": 16}, headers=loopback_auth_headers()).status_code == 422

        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--autoplay-policy=no-user-gesture-required", "--mute-audio"])
            page = browser.new_page(viewport={"width": 1400, "height": 900})
            console_errors = []
            failed_responses = []
            page.on("console", lambda message: console_errors.append(message.text) if message.type == "error" else None)
            page.on("response", lambda response: failed_responses.append(f"{response.status} {response.url}") if response.status >= 400 else None)
            page.add_init_script("""
              class FakeMidiInput {
                constructor(id, name) { this.id = id; this.name = name; this.onmidimessage = null }
                send(data) { if (this.onmidimessage) this.onmidimessage({ data: new Uint8Array(data) }) }
              }
              const inputs = new Map()
              for (const [id, name] of [['dev-a','Controller A'],['dev-b','Controller B']]) inputs.set(id, new FakeMidiInput(id, name))
              const access = { inputs, onstatechange: null }
              Object.defineProperty(window, '__fakeMidi', { value: {
                inputs,
                send(id, data) { inputs.get(id)?.send(data) },
                add(id, name) { inputs.set(id, new FakeMidiInput(id, name)); access.onstatechange?.() },
                remove(id) { inputs.delete(id); access.onstatechange?.() },
              }})
              window.__midiRequestCount = 0
              Object.defineProperty(navigator, 'requestMIDIAccess', {
                configurable: true,
                value: async () => {
                  window.__midiRequestCount += 1
                  return access
                },
              })
              window.__oscLog = []
              const originalOscStart = OscillatorNode.prototype.start
              const originalOscStop = OscillatorNode.prototype.stop
              OscillatorNode.prototype.start = function(...args) {
                window.__oscLog.push({ type: 'start', frequency: this.frequency.value, time: performance.now() })
                return originalOscStart.apply(this, args)
              }
              OscillatorNode.prototype.stop = function(...args) {
                window.__oscLog.push({ type: 'stop', frequency: this.frequency.value, time: performance.now() })
                return originalOscStop.apply(this, args)
              }
            """)
            page.goto(base + "?midiroutingqa=1", wait_until="networkidle")
            page.wait_for_selector(".track-card")
            if page.locator(".mixer-panel").count() == 0:
                page.locator(".mixer-toggle").click()
            page.wait_for_selector(".mixer-panel")

            assert page.evaluate("() => window.__midiRequestCount") == 0
            open_midi_input_popover(page, "Vocal")
            page.get_by_test_id("mixer-midi-connect-button").first.click()
            page.wait_for_timeout(200)
            assert page.evaluate("() => window.__midiRequestCount") == 1

            device_select = page.get_by_label("Vocal MIDI input device")
            channel_select = page.get_by_label("Vocal MIDI input channel")
            mode_select = page.get_by_label("Vocal MIDI input mode")
            monitor_button = page.get_by_label("Vocal MIDI monitor")
            device_select.wait_for()
            assert "Controller A" in device_select.inner_text()
            assert "Controller B" in device_select.inner_text()
            assert channel_select.input_value() == "2"  # patched before load; zero-based Ch 3
            device_select.select_option(value="dev-a")
            page.wait_for_timeout(900)
            saved = httpx.get(f"{base}/api/projects/{project_id}", headers=loopback_auth_headers()).json()
            track = saved["tracks"][0]
            assert track["midi_input_device_id"] == "dev-a"
            assert track["midi_input_device_name"] == "Controller A"
            assert track["midi_input_channel"] == 2
            page.screenshot(path=str(ARTIFACTS / "01_midi_input_routing.png"))

            # Undo/redo are real project operations even when initiated from the toolbar.
            page.locator('button[aria-label="Undo"]').click()
            page.wait_for_timeout(500)
            assert httpx.get(f"{base}/api/projects/{project_id}", headers=loopback_auth_headers()).json()["tracks"][0]["midi_input_device_id"] is None
            page.locator('button[aria-label="Redo"]').click()
            page.wait_for_timeout(700)
            assert httpx.get(f"{base}/api/projects/{project_id}", headers=loopback_auth_headers()).json()["tracks"][0]["midi_input_device_id"] == "dev-a"

            # Hotplug is reflected without a reload.
            page.evaluate("window.__fakeMidi.add('dev-c','Controller C')")
            page.wait_for_timeout(250)
            assert "Controller C" in device_select.inner_text()

            assert mode_select.input_value() == "monophonic"
            assert "active" in (monitor_button.get_attribute("class") or "")

            def osc_log():
                return page.evaluate("() => window.__oscLog")

            def osc_events(kind, frequency, since=0):
                return [item for item in osc_log()[since:] if item["type"] == kind and abs(item["frequency"] - frequency) < 1.0]

            # MIDI monitoring is on by default but still honors exact device/channel routing.
            wrong_base = len(osc_log())
            page.evaluate("window.__fakeMidi.send('dev-b',[0x92,67,100])")
            page.evaluate("window.__fakeMidi.send('dev-a',[0x91,67,100])")
            page.wait_for_timeout(120)
            assert osc_events("start", 392.0, wrong_base) == []

            # Virtual keyboard monitoring is also real, and toggling the keyboard off
            # finalizes held monitored notes instead of leaving sustained oscillators.
            virtual_base = len(osc_log())
            page.keyboard.press("/")
            page.wait_for_timeout(140)
            page.keyboard.down("a")
            page.wait_for_timeout(90)
            assert osc_events("start", 261.63, virtual_base)
            page.keyboard.press("/")
            page.wait_for_timeout(100)
            assert osc_events("stop", 261.63, virtual_base)
            page.keyboard.up("a")

            # Monophonic compatibility mode uses explicit last-note-priority live monitoring.
            mono_base = len(osc_log())
            page.evaluate("window.__fakeMidi.send('dev-a',[0x92,60,100])")
            page.wait_for_timeout(90)
            assert osc_events("start", 261.63, mono_base)
            page.evaluate("window.__fakeMidi.send('dev-a',[0x92,62,100])")
            page.wait_for_timeout(90)
            assert osc_events("stop", 261.63, mono_base)
            assert osc_events("start", 293.66, mono_base)
            page.evaluate("window.__fakeMidi.send('dev-a',[0x82,60,0])")
            page.evaluate("window.__fakeMidi.send('dev-a',[0x82,62,0])")
            page.wait_for_timeout(120)

            # Polyphonic mode permits overlapping monitored tones; this is an explicit
            # BDF Studio interpretation because ACE does not document live overlap behavior.
            mode_select.select_option(value="polyphonic")
            page.wait_for_timeout(850)
            assert httpx.get(f"{base}/api/projects/{project_id}", headers=loopback_auth_headers()).json()["tracks"][0]["midi_input_mode"] == "polyphonic"
            page.locator('button[aria-label="Undo"]').click()
            page.wait_for_timeout(600)
            assert httpx.get(f"{base}/api/projects/{project_id}", headers=loopback_auth_headers()).json()["tracks"][0]["midi_input_mode"] == "monophonic"
            assert mode_select.input_value() == "monophonic"
            page.locator('button[aria-label="Redo"]').click()
            page.wait_for_timeout(700)
            assert httpx.get(f"{base}/api/projects/{project_id}", headers=loopback_auth_headers()).json()["tracks"][0]["midi_input_mode"] == "polyphonic"
            assert mode_select.input_value() == "polyphonic"
            poly_base = len(osc_log())
            page.evaluate("window.__fakeMidi.send('dev-a',[0x92,64,100])")
            page.wait_for_timeout(70)
            page.evaluate("window.__fakeMidi.send('dev-a',[0x92,65,100])")
            page.wait_for_timeout(100)
            assert osc_events("start", 329.63, poly_base)
            assert osc_events("start", 349.23, poly_base)
            assert osc_events("stop", 329.63, poly_base) == []
            mode_select.select_option(value="monophonic")
            page.wait_for_timeout(850)
            assert osc_events("stop", 329.63, poly_base)
            page.evaluate("window.__fakeMidi.send('dev-a',[0x82,64,0])")
            page.evaluate("window.__fakeMidi.send('dev-a',[0x82,65,0])")
            page.wait_for_timeout(100)
            mode_select.select_option(value="polyphonic")
            page.wait_for_timeout(850)

            # Disconnecting a hardware input stops its monitored notes instead of
            # leaving a sustained phantom tone; reconnecting restores hotplug capture.
            disconnect_base = len(osc_log())
            page.evaluate("window.__fakeMidi.send('dev-a',[0x92,69,100])")
            page.wait_for_timeout(90)
            assert osc_events("start", 440.0, disconnect_base)
            page.evaluate("window.__fakeMidi.remove('dev-a')")
            page.wait_for_timeout(160)
            assert osc_events("stop", 440.0, disconnect_base)
            page.evaluate("window.__fakeMidi.add('dev-a','Controller A')")
            page.wait_for_timeout(180)

            # The mixer headphone Monitor Switch persists through the generic track atom;
            # recording remains independent when monitoring is off.
            monitor_button.click()
            page.wait_for_timeout(850)
            assert httpx.get(f"{base}/api/projects/{project_id}", headers=loopback_auth_headers()).json()["tracks"][0]["midi_monitor_enabled"] is False
            assert "active" not in (monitor_button.get_attribute("class") or "")
            muted_base = len(osc_log())
            page.evaluate("window.__fakeMidi.send('dev-a',[0x92,67,100])")
            page.wait_for_timeout(100)
            assert osc_events("start", 392.0, muted_base) == []
            page.evaluate("window.__fakeMidi.send('dev-a',[0x82,67,0])")
            monitor_button.click()
            page.wait_for_timeout(850)
            assert httpx.get(f"{base}/api/projects/{project_id}", headers=loopback_auth_headers()).json()["tracks"][0]["midi_monitor_enabled"] is True
            page.screenshot(path=str(ARTIFACTS / "04_midi_monitor_modes.png"))

            # Exact device+channel filtering: wrong device/channel events are ignored; dev-a/channel-3 records.
            page.locator(".record-toggle").click()
            page.wait_for_timeout(350)
            assert "MIDI" in page.locator(".record-toggle").inner_text()
            page.evaluate("window.__fakeMidi.send('dev-b',[0x92,60,100])")
            page.wait_for_timeout(40)
            page.evaluate("window.__fakeMidi.send('dev-b',[0x82,60,0])")
            page.evaluate("window.__fakeMidi.send('dev-a',[0x91,62,100])")
            page.wait_for_timeout(40)
            page.evaluate("window.__fakeMidi.send('dev-a',[0x81,62,0])")
            page.evaluate("window.__fakeMidi.send('dev-a',[0x92,64,101])")
            page.wait_for_timeout(180)
            page.evaluate("window.__fakeMidi.send('dev-a',[0x82,64,0])")
            page.wait_for_timeout(120)
            page.keyboard.press(" ")
            page.wait_for_timeout(1200)
            saved = httpx.get(f"{base}/api/projects/{project_id}", headers=loopback_auth_headers()).json()
            notes = saved["tracks"][0]["notes"] + (saved["tracks"][1]["notes"] if len(saved["tracks"]) > 1 else [])
            recorded = [note for note in notes if note["start_ticks"] < 9600]
            assert len(recorded) == 1
            assert recorded[0]["pitch"] == 64
            assert recorded[0]["velocity"] == 101
            assert recorded[0]["duration_ticks"] >= 40
            page.screenshot(path=str(ARTIFACTS / "02_filtered_midi_recording.png"))

            # A disconnected selected device remains visible as unavailable and persists across reload.
            page.evaluate("window.__fakeMidi.remove('dev-a')")
            page.wait_for_timeout(250)
            assert "Unavailable: Controller A" in device_select.inner_text()
            page.reload(wait_until="networkidle")
            if page.locator(".mixer-panel").count() == 0:
                page.locator(".mixer-toggle").click()
            page.wait_for_selector(".mixer-panel")
            open_midi_input_popover(page, "Vocal")
            page.evaluate("window.__fakeMidi.remove('dev-a')")
            page.wait_for_timeout(250)
            device_select = page.get_by_label("Vocal MIDI input device")
            assert "Unavailable: Controller A" in device_select.inner_text()
            assert device_select.input_value() == "dev-a"
            assert page.get_by_label("Vocal MIDI input channel").input_value() == "2"
            assert page.get_by_label("Vocal MIDI input mode").input_value() == "polyphonic"
            assert "active" in (page.get_by_label("Vocal MIDI monitor").get_attribute("class") or "")

            page.set_viewport_size({"width": 980, "height": 760})
            page.wait_for_timeout(250)
            overflow = page.evaluate("""() => {
              const panel = document.querySelector('.mixer-panel')
              const rows = [...document.querySelectorAll('.mixer-input-inline.midi-input')].map(el => [el.clientWidth, el.scrollWidth])
              return { panel: [panel.clientWidth, panel.scrollWidth], rows }
            }""")
            assert overflow["panel"][0] == overflow["panel"][1]
            assert all(client == scroll for client, scroll in overflow["rows"])
            page.screenshot(path=str(ARTIFACTS / "03_unavailable_narrow_layout.png"))

            assert console_errors == []
            assert failed_responses == []
            (ARTIFACTS / "results.json").write_text(json.dumps({
                "passed": True,
                "project_id": project_id,
                "recorded_pitch": recorded[0]["pitch"],
                "recorded_velocity": recorded[0]["velocity"],
                "midi_input_mode": "polyphonic",
                "midi_monitor_enabled": True,
                "console_errors": console_errors,
                "failed_responses": failed_responses,
            }, indent=2), encoding="utf-8")
            browser.close()
    finally:
        server.kill()
        server.wait(timeout=5)
