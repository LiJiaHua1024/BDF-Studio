"""RECD-07 regression: window blur must release external MIDI monitored notes (no hanging tones)."""
from __future__ import annotations

import ctypes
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


def _loopmidi_output_index(name: str = "BDF_QA_MIDI") -> int | None:
    if sys.platform != "win32":
        return None
    from ctypes import wintypes

    winmm = ctypes.WinDLL("winmm")

    class MIDIOUTCAPSW(ctypes.Structure):
        _fields_ = [
            ("wMid", wintypes.WORD), ("wPid", wintypes.WORD), ("vDriverVersion", wintypes.UINT),
            ("szPname", wintypes.WCHAR * 32), ("wTechnology", wintypes.WORD), ("wVoices", wintypes.WORD),
            ("wNotes", wintypes.WORD), ("wChannelMask", wintypes.WORD), ("dwSupport", wintypes.DWORD),
        ]

    for index in range(winmm.midiOutGetNumDevs()):
        caps = MIDIOUTCAPSW()
        winmm.midiOutGetDevCapsW(index, ctypes.byref(caps), ctypes.sizeof(caps))
        if caps.szPname == name:
            return index
    return None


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


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_window_blur_releases_external_midi_monitored_notes(tmp_path):
    output_index = _loopmidi_output_index()
    if output_index is None:
        pytest.skip("real loopMIDI output port BDF_QA_MIDI not available")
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
    from ctypes import wintypes

    winmm = ctypes.WinDLL("winmm")
    handle = wintypes.HANDLE()
    try:
        _wait_health(base)
        project = httpx.post(f"{base}/api/projects", json={"title": "MIDI Blur Release QA"}, headers=loopback_auth_headers()).json()
        project_id = project["id"]
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--autoplay-policy=no-user-gesture-required", "--mute-audio"])
            try:
                context = browser.new_context(viewport={"width": 1400, "height": 900}, locale="en-US", permissions=["midi", "midi-sysex"])
                page = context.new_page()
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.add_init_script("""
                  localStorage.setItem('bdf_studio_ui_locale','en');
                  localStorage.setItem('bdf_studio_first_run_template_welcome_dismissed','1');
                  window.__oscLog = [];
                  const originalStart = OscillatorNode.prototype.start;
                  const originalStop = OscillatorNode.prototype.stop;
                  OscillatorNode.prototype.start = function(...args) {
                    window.__oscLog.push({id: window.__oscLog.length, event: 'start', frequency: this.frequency.value});
                    this.__qaOscId = window.__oscLog.length - 1;
                    return originalStart.apply(this, args);
                  };
                  OscillatorNode.prototype.stop = function(...args) {
                    window.__oscLog.push({id: this.__qaOscId, event: 'stop', frequency: this.frequency.value});
                    return originalStop.apply(this, args);
                  };
                """)
                page.goto(base, wait_until="domcontentloaded")
                page.wait_for_selector(".arrangement-view canvas", timeout=15000)
                page.evaluate("id => localStorage.setItem('bdf_studio_current_project_id', id)", project_id)
                page.reload(wait_until="domcontentloaded")
                page.wait_for_selector(".arrangement-view canvas", timeout=15000)
                page.wait_for_timeout(800)
                page.get_by_test_id("midi-clock-control").click()
                page.wait_for_selector(".midi-clock-popover", timeout=4000)
                page.wait_for_function("""() => {
                    const el = document.querySelector('[data-testid="midi-clock-input-select"]');
                    return Boolean(el && Array.from(el.options || []).some(o => (o.textContent || '').trim() === 'BDF_QA_MIDI'));
                }""", timeout=8000)
                page.locator(".recording-prefs-backdrop").click()
                page.wait_for_timeout(200)
                page.locator(".track-card").first.click()
                page.wait_for_timeout(300)
                assert winmm.midiOutOpen(ctypes.byref(handle), ctypes.c_uint(output_index), 0, 0, 0) == 0
                page.evaluate("() => { window.__oscLog.length = 0 }")
                note_on = 0x90 | (60 << 8) | (100 << 16)
                assert winmm.midiOutShortMsg(handle, wintypes.DWORD(note_on)) == 0
                page.wait_for_function("() => window.__oscLog.filter(e => e.event === 'start').length >= 2", timeout=4000)
                active_before = page.evaluate("""() => {
                    const active = new Set();
                    for (const entry of window.__oscLog) {
                        if (entry.event === 'start') active.add(entry.frequency);
                        else active.delete(entry.frequency);
                    }
                    return active.size;
                }""")
                assert active_before == 2, active_before
                page.evaluate("() => window.dispatchEvent(new Event('blur'))")
                page.wait_for_timeout(250)
                active_after = page.evaluate("""() => {
                    const active = new Set();
                    for (const entry of window.__oscLog) {
                        if (entry.event === 'start') active.add(entry.frequency);
                        else active.delete(entry.frequency);
                    }
                    return active.size;
                }""")
                assert active_after == 0, f"monitored MIDI note kept sounding after window blur: active={active_after}"
                assert errors == [], errors
                context.close()
            finally:
                browser.close()
    finally:
        try:
            winmm.midiOutClose(handle)
        except Exception:
            pass
        server.kill()
        server.wait(timeout=5)
