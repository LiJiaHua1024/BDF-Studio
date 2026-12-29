"""Targeted E2E regressions for Windows desktop UX fixes:
1. Studio Demo ('晚风与星海') keeps Piano Roll notes visible across clips during Play/Pause.
2. Scrolled notes & enabled phoneme strips never paint over left piano keys (strict canvas clipping).
3. Frameless Tauri desktop bridge supports UI zoom hotkeys, dirty close tracking, and visible close errors.
"""
from __future__ import annotations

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


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _wait_health(base: str) -> None:
    deadline = time.time() + 12
    while time.time() < deadline:
        try:
            if httpx.get(f"{base}/api/health", timeout=0.5, headers=loopback_auth_headers()).status_code == 200:
                return
        except Exception:
            time.sleep(0.1)
    raise RuntimeError("server did not start")


def _start_server(tmp_path: Path) -> tuple[subprocess.Popen, str]:
    port = _free_port()
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(tmp_path / "data")
    env["BDF_STUDIO_PORT"] = str(port)
    env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
    server = subprocess.Popen(
        [sys.executable, "-m", "bdf_studio.server.app"],
        cwd=ROOT,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    base = f"http://127.0.0.1:{port}"
    _wait_health(base)
    return server, base


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_demo_playback_keeps_pianoroll_notes_visible_and_clips_keyboard_canvas(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or "") or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    server, base = _start_server(tmp_path)
    try:
        demo = httpx.post(f"{base}/api/projects/studio-demo", headers=loopback_auth_headers()).json()
        project_id = demo["id"]
        track = demo["tracks"][0]
        clips = sorted(track["vocal_clips"], key=lambda item: item["start_ticks"])
        assert len(clips) >= 2
        clip1 = clips[1]
        assert clip1["name"] != clips[0]["name"]

        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            try:
                page = browser.new_page(viewport={"width": 1400, "height": 900})
                errors = []
                page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
                page.add_init_script(f"window.localStorage.setItem('bdf_studio_current_project_id', {project_id!r});")
                page.goto(base, wait_until="networkidle")
                page.wait_for_selector(".piano-roll-canvas", timeout=8000)
                page.wait_for_selector(".v2-clip-title-static, .v2-clip-title-btn strong", timeout=5000)

                assert page.locator(".v2-empty-roll-hint").count() == 0

                # Scroll piano roll near the boundary between clip0 (Verse 1A) and clip1 (Verse 1B),
                # seek just before clip1["start_ticks"] on the piano roll ruler, and press Play.
                scroll_target = max(0, clip1["start_ticks"] - 1440)
                seek_target = max(clips[0]["start_ticks"] + 120, clip1["start_ticks"] - 360)
                canvas = page.locator(".piano-roll-canvas")
                box = canvas.bounding_box()
                assert box
                steps = 12
                delta_x_per_step = scroll_target / (2.0 * steps)
                page.mouse.move(box["x"] + 260, box["y"] + 160)
                for _ in range(steps):
                    page.mouse.wheel(delta_x_per_step, 0)
                    page.wait_for_timeout(30)

                # At default pxPerBeat=112, ppq=480: x = 74 + ((seek_target - scroll_target) / 480) * 112
                seek_x = 74.0 + ((seek_target - scroll_target) / 480.0) * 112.0
                page.mouse.click(box["x"] + seek_x, box["y"] + 12)
                page.wait_for_selector(".v2-clip-title-btn strong", timeout=5000)
                assert page.locator(".v2-clip-title-btn strong").inner_text().strip() == clips[0]["name"]

                # Start playback and let followPlayback advance into clip1 (Verse 1B)
                page.locator(".play-button").click()
                page.wait_for_function(
                    """expectedName => {
                      const titleEl = document.querySelector('.v2-clip-title-btn strong')
                      return Boolean(titleEl && titleEl.textContent && titleEl.textContent.trim() === expectedName)
                    }""",
                    arg=clip1["name"],
                    timeout=8000,
                )
                assert page.locator(".v2-empty-roll-hint").count() == 0

                # Sample note pixels on grid right area (x >= 70) during active playback - must not go blank!
                track_hex = (track.get("color") or "#7c5cff").lstrip("#")
                tr = int(track_hex[0:2], 16)
                tg = int(track_hex[2:4], 16)
                tb = int(track_hex[4:6], 16)
                has_note_pixels_playing = page.evaluate(
                    """target => {
                      const canvas = document.querySelector('.piano-roll-canvas')
                      const ctx = canvas.getContext('2d')
                      const dpr = window.devicePixelRatio || 1
                      const startX = Math.floor(72 * dpr)
                      const startY = Math.floor(34 * dpr)
                      const w = canvas.width - startX
                      const h = Math.max(1, canvas.height - Math.floor(92 * dpr))
                      const data = ctx.getImageData(startX, startY, w, h).data
                      let matched = 0
                      for (let i = 0; i < data.length; i += 4) {
                        if (
                          Math.abs(data[i] - target.r) < 35 &&
                          Math.abs(data[i + 1] - target.g) < 35 &&
                          Math.abs(data[i + 2] - target.b) < 35
                        ) {
                          matched++
                          if (matched >= 20) return true
                        }
                      }
                      return false
                    }""",
                    {"r": tr, "g": tg, "b": tb},
                )
                assert has_note_pixels_playing is True
                page.locator(".play-button").click()
                page.wait_for_timeout(150)

                # Now create a purple track (#7c5cff) with a wide note overlapping left edge + green phoneme strip
                purple_proj = httpx.post(f"{base}/api/projects", json={"title": "Clipping Proof QA"}, headers=loopback_auth_headers()).json()
                t0 = purple_proj["tracks"][0]
                t0["color"] = "#7c5cff"
                t0["notes"] = [
                    {
                        "id": "n_clip_check",
                        "start_ticks": 0,
                        "duration_ticks": 1920,
                        "pitch": 67,
                        "lyric": "啊",
                        "velocity": 100,
                        "phonemes": [
                            {"symbol": "a", "start_ms": 0.0, "duration_ms": 800.0, "is_vowel": True, "locked": True},
                        ],
                        "pitch_curve": [],
                        "pitch_snap_first": True,
                        "vibrato": None,
                        "techniques": [],
                    }
                ]
                httpx.put(f"{base}/api/projects/{purple_proj['id']}", json=purple_proj, headers=loopback_auth_headers())

                page.evaluate(
                    """pid => {
                      window.localStorage.setItem('bdf_studio_current_project_id', pid)
                      window.localStorage.setItem('bdf_studio_show_phoneme_strip', 'on')
                    }""",
                    purple_proj["id"],
                )
                page.reload(wait_until="networkidle")
                page.wait_for_selector(".piano-roll-canvas", timeout=8000)

                # Scroll right slightly so the note crosses x = KEY_WIDTH (74px)
                box = page.locator(".piano-roll-canvas").bounding_box()
                assert box
                page.mouse.move(box["x"] + 220, box["y"] + 160)
                page.mouse.wheel(180, 0)
                page.wait_for_timeout(200)

                # Inspect white-key interior column (x in 36..50, excluding black key 32..51) -> must contain NO purple/green bleed!
                bleed = page.evaluate("""(() => {
                  const canvas = document.querySelector('.piano-roll-canvas')
                  const ctx = canvas.getContext('2d')
                  const dpr = window.devicePixelRatio || 1
                  const x = Math.floor(54 * dpr)
                  const yStart = Math.floor(32 * dpr)
                  const yEnd = Math.max(yStart + 1, canvas.height - Math.floor(60 * dpr))
                  const data = ctx.getImageData(x, yStart, Math.max(1, Math.floor(4 * dpr)), yEnd - yStart).data
                  let purpleCount = 0
                  let greenCount = 0
                  for (let i = 0; i < data.length; i += 4) {
                    const r = data[i], g = data[i + 1], b = data[i + 2]
                    if (b > 200 && r > 90 && g < 130) purpleCount++
                    if (g > 130 && r < 80 && b > 100 && b < 180) greenCount++
                  }
                  return { purpleCount, greenCount }
                })()""")
                assert bleed == {"purpleCount": 0, "greenCount": 0}, bleed
                assert errors == [], errors
                page.close()
            finally:
                browser.close()
    finally:
        server.terminate()
        server.wait(timeout=5)


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_tauri_zoom_hotkeys_dirty_flag_and_visible_close_error(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or "") or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    server, base = _start_server(tmp_path)
    try:
        httpx.post(f"{base}/api/projects", json={"title": "Tauri Bridge QA"}, headers=loopback_auth_headers())
        tauri_mock = """
window.__tauriCalls = [];
window.__tauriFailClose = false;
window.__tauriZoomSupported = true;
window.__TAURI_INTERNALS__ = {
  invoke(cmd, args) {
    window.__tauriCalls.push({ cmd, args: args || {} });
    if (cmd === 'get_desktop_token') return Promise.resolve('tauri-test-token');
    if (cmd === 'take_initial_open_file') return Promise.resolve(null);
    if (cmd === 'desktop_window_state') return Promise.resolve({ ok: true, minimized: false, maximized: false, frameless: true });
    if (cmd === 'desktop_set_zoom') {
      if (!window.__tauriZoomSupported) return Promise.reject(new Error('not allowed'));
      return Promise.resolve(args.zoom);
    }
    if (cmd === 'desktop_resolve_close' && window.__tauriFailClose) {
      return Promise.resolve({ ok: false, error: 'Simulated close failure' });
    }
    return Promise.resolve({ ok: true });
  }
};
"""
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            try:
                page = browser.new_page(viewport={"width": 1400, "height": 900})
                page.add_init_script(tauri_mock)
                page.goto(f"{base}/?desktop=1&shell=tauri&chrome=frameless", wait_until="networkidle")
                page.wait_for_selector(".transport-bar .desktop-window-controls", timeout=8000)
                page.wait_for_selector(".title-input", timeout=5000)

                # Clean BDF Studio titlebar without long dash and click-through brand children for drag
                assert page.locator(".desktop-window-brand .desktop-window-title").inner_text().strip() == "BDF Studio"
                brand_pe = page.evaluate("""() => ({
                  title: getComputedStyle(document.querySelector('.desktop-window-brand .desktop-window-title')).pointerEvents,
                  svg: getComputedStyle(document.querySelector('.desktop-window-brand svg')).pointerEvents,
                })""")
                assert brand_pe == {"title": "none", "svg": "none"}

                # Zoom in with Ctrl+Shift++ (Shift+Equal) -> 1.1 (native succeeds, CSS zoom cleared), then Ctrl+0 -> 1.0
                page.keyboard.press("Control+Shift+Equal")
                page.wait_for_function("window.__tauriCalls.some(c => c.cmd === 'desktop_set_zoom' && Math.abs(c.args.zoom - 1.1) < 1e-6)")
                page.wait_for_selector(".ui-zoom-toast", timeout=3000)
                assert "110%" in page.locator(".ui-zoom-toast").inner_text()
                assert page.evaluate("window.localStorage.getItem('bdf_studio_ui_zoom')") == "1.1"
                assert page.evaluate("document.documentElement.style.zoom") == ""

                # If native desktop_set_zoom fails/rejects, CSS zoom fallback engages cleanly.
                # The zoom ladder is 1.0 -> 1.1 -> 1.25 since 8b4d0cc4 (multi-DPI steps).
                page.evaluate("window.__tauriZoomSupported = false")
                page.keyboard.press("Control+Shift+Equal")
                page.wait_for_function("document.documentElement.style.zoom === '1.25'", timeout=3000)
                page.evaluate("window.__tauriZoomSupported = true")

                page.keyboard.press("Control+0")
                page.wait_for_function("window.__tauriCalls.filter(c => c.cmd === 'desktop_set_zoom').at(-1)?.args.zoom === 1")
                assert page.evaluate("window.localStorage.getItem('bdf_studio_ui_zoom')") == "1"
                assert page.evaluate("document.documentElement.style.zoom") == ""

                # Editing project title syncs desktop_set_dirty(true)
                page.locator(".title-input").fill("Edited Dirty Title")
                page.wait_for_function("window.__tauriCalls.some(c => c.cmd === 'desktop_set_dirty' && c.args.dirty === true)", timeout=4000)

                # If close action returns failure on clean close, error modal must appear rather than remaining invisible!
                page.evaluate("window.__tauriFailClose = true")
                page.evaluate(
                    """() => {
                      const titleEl = document.querySelector('.title-input');
                      return Boolean(titleEl);
                    }"""
                )
                # Trigger failing discard resolve
                page.evaluate("window.__bdfStudioCloseRequested()")
                page.wait_for_selector(".desktop-close-modal .bdf-btn.danger", timeout=3000)
                page.locator(".desktop-close-modal .bdf-btn.danger").click()
                page.wait_for_selector('.desktop-close-modal [role="alert"]', timeout=3000)
                assert "Simulated close failure" in page.locator('.desktop-close-modal [role="alert"]').inner_text()
                page.close()
            finally:
                browser.close()
    finally:
        server.terminate()
        server.wait(timeout=5)
