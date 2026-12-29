"""Layer 4 Runtime DOM & Computed-Style Audit for Native Browser Controls.

Boots the real BDF Studio backend serving the production frontend bundle,
navigates across the main DAW shell, ALL Studio Drawer tabs (Voice, Lyrics, AI,
Library, Jobs, Export, Setup/Diagnostics), Mixer, Project Manager, and
DawDialogHost confirmation modal, capturing screenshots and verifying via live
`getComputedStyle()` that:
  1. Zero visible native `<audio>`, `<progress>`, `<meter>`, `<details>`, `<summary>`,
     `<dialog>`, `<input type="number|range|checkbox|radio|color|file">`, or `<select>`
     escape outside `.bdf-*` DAW primitive wrappers.
  2. Zero visible `<button>` elements fall back to browser-native default styling
     (`appearance !== 'none'` or browser gray buttonface `rgb(239, 239, 239)`).
  3. Zero native `window.confirm/alert/prompt` dialogs fire on destructive actions;
     instead `[data-testid="daw-dialog-cancel"]` renders inside `DawDialogHost`.
"""

import os
import socket
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlunparse

import httpx
import numpy as np
import pytest
import soundfile as sf

from bdf_studio.core.models import AudioClip, Project, Track, TrackType
from bdf_studio.core.project_store import ProjectStore
from tests.browser_utils import default_browser_executable, loopback_auth_headers, open_studio_tab

ROOT = Path(__file__).resolve().parent.parent
ARTIFACTS = ROOT / "artifacts" / "e2e_screenshots" / "native_controls_audit"

DOM_AUDIT_JS = """
() => {
  const violations = [];
  const isVisible = (el) => {
    const style = window.getComputedStyle(el);
    if (style.display === 'none' || style.visibility === 'hidden') return false;
    if (parseFloat(style.opacity || '1') <= 0.02) return false;
    const rect = el.getBoundingClientRect();
    return rect.width > 0.5 && rect.height > 0.5;
  };

  for (const el of document.querySelectorAll('audio, progress, meter, details, summary, dialog')) {
    if (isVisible(el)) {
      violations.push({
        rule: 'visible-native-tag',
        tag: el.tagName.toLowerCase(),
        cls: el.className || '',
      });
    }
  }

  for (const el of document.querySelectorAll('select, input')) {
    const tag = el.tagName.toLowerCase();
    const type = (el.getAttribute('type') || 'text').toLowerCase();
    const banned = tag === 'select' || !['text', 'password', 'email'].includes(type);
    if (!banned) continue;
    if (isVisible(el)) {
      violations.push({
        rule: 'visible-native-control',
        tag,
        type,
        cls: el.className || '',
      });
    }
  }

  for (const btn of document.querySelectorAll('button')) {
    if (!isVisible(btn)) continue;
    const style = window.getComputedStyle(btn);
    const appearance = style.appearance || style.webkitAppearance || '';
    if (appearance && appearance !== 'none') {
      violations.push({
        rule: 'native-button-appearance',
        cls: btn.className || '',
        text: (btn.textContent || '').trim().slice(0, 40),
        appearance,
      });
    }
    const bg = style.backgroundColor || '';
    if (bg === 'rgb(239, 239, 239)' || bg === 'rgb(240, 240, 240)' || bg === 'rgb(221, 221, 221)') {
      violations.push({
        rule: 'unstyled-gray-button',
        cls: btn.className || '',
        text: (btn.textContent || '').trim().slice(0, 40),
        bg,
      });
    }
  }

  for (const v of document.querySelectorAll('video')) {
    if (v.controls) {
      violations.push({ rule: 'native-video-controls', cls: v.className || '' });
    }
  }

  return {
    checkedButtons: document.querySelectorAll('button').length,
    violations,
  };
}
"""


def _unused_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _local_base_url(port: int) -> str:
    return urlunparse(("http", f"127.0.0.1:{port}", "", "", "", ""))


def wait_health(base: str):
    deadline = time.time() + 30
    while time.time() < deadline:
        try:
            if httpx.get(f"{base}/api/health", timeout=0.5, headers=loopback_auth_headers()).status_code == 200:
                return
        except Exception:
            time.sleep(0.1)
    raise RuntimeError("server did not start")


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_runtime_no_native_controls_audit(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path(os.environ.get("BDF_STUDIO_CHROME") or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    data = tmp_path / "data"
    source = tmp_path / "audit-sample.wav"
    sr = 22050
    t = np.arange(sr) / sr
    sf.write(str(source), 0.15 * np.sin(2 * np.pi * 440 * t), sr, subtype="PCM_24")

    project = Project(title="Native Control Audit")
    track = Track(name="Audio 1", type=TrackType.AUDIO)
    track.clips.append(AudioClip(path=str(source), start_ticks=0, duration_ticks=960, label="Audit Tone"))
    project.tracks.append(track)
    ProjectStore(data / "projects").save(project)

    port = _unused_port()
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(data)
    env["BDF_STUDIO_PORT"] = str(port)
    env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
    server = subprocess.Popen(
        [sys.executable, "-m", "bdf_studio.server.app"],
        cwd=ROOT,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    base = _local_base_url(port)
    try:
        wait_health(base)
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            page = browser.new_page(viewport={"width": 1440, "height": 900}, locale="en-US")
            native_dialogs = []
            page.on("dialog", lambda d: (native_dialogs.append(d.message), d.dismiss()))

            page.goto(base + "/?qa=native-audit", wait_until="networkidle")
            page.wait_for_timeout(800)

            # 1. Main workspace
            res_main = page.evaluate(DOM_AUDIT_JS)
            assert res_main["checkedButtons"] > 10
            assert res_main["violations"] == [], f"Main workspace violations: {res_main['violations']}"
            page.screenshot(path=str(ARTIFACTS / "01_main_workspace.png"), full_page=False)

            # 2-8. Every Studio Drawer tab
            drawer_tabs = [
                ("voice", "02_drawer_voice.png"),
                ("lyrics", "03_drawer_lyrics.png"),
                ("ai", "04_drawer_ai.png"),
                ("library", "05_drawer_library.png"),
                ("jobs", "06_drawer_jobs.png"),
                ("export", "07_drawer_export.png"),
                ("system", "08_drawer_setup.png"),
            ]
            for tab_id, shot_name in drawer_tabs:
                open_studio_tab(page, tab_id)
                page.wait_for_timeout(450)
                if tab_id == "library":
                    lib_metrics = page.evaluate(
                        """() => {
                            const btns = Array.from(document.querySelectorAll('.media-smart-collections button'));
                            return btns.map(b => {
                                const r = b.getBoundingClientRect();
                                const s = window.getComputedStyle(b);
                                return {
                                    w: r.width,
                                    h: r.height,
                                    bg: s.backgroundColor,
                                    color: s.color,
                                    appearance: s.appearance || s.webkitAppearance || '',
                                };
                            });
                        }"""
                    )
                    assert len(lib_metrics) >= 1, "Expected .media-smart-collections buttons to render"
                    for m in lib_metrics:
                        assert m["w"] > 20 and m["h"] > 16, f"Smart collection button collapsed: {m}"
                        assert m["bg"] not in ("rgb(239, 239, 239)", "rgb(240, 240, 240)"), f"Gray native bg: {m}"
                if tab_id == "system":
                    disclosures = page.locator(".bdf-disclosure-summary")
                    if disclosures.count() > 0:
                        disclosures.first.click()
                        page.wait_for_timeout(200)
                res_tab = page.evaluate(DOM_AUDIT_JS)
                assert res_tab["violations"] == [], f"Drawer tab '{tab_id}' violations: {res_tab['violations']}"
                page.screenshot(path=str(ARTIFACTS / shot_name), full_page=False)

            # Close Studio Drawer before clicking Dock / Transport controls underneath
            close_drawer_btn = page.locator(".studio-drawer-close").first
            if close_drawer_btn.count() > 0 and close_drawer_btn.is_visible():
                close_drawer_btn.click()
                page.wait_for_timeout(250)
            else:
                page.keyboard.press("Escape")
                page.wait_for_timeout(250)

            # 9. Mixer panel via Studio Dock
            mixer_btn = page.locator("button[aria-label='Dock Mixer']").first
            if mixer_btn.count() > 0 and mixer_btn.is_visible():
                mixer_btn.click()
                page.wait_for_timeout(400)
                res_mixer = page.evaluate(DOM_AUDIT_JS)
                assert res_mixer["violations"] == [], f"Mixer panel violations: {res_mixer['violations']}"
                page.screenshot(path=str(ARTIFACTS / "09_mixer_panel.png"), full_page=False)
                mixer_btn.click()
                page.wait_for_timeout(250)

            # 10. MIDI Clock popover via TransportBar
            midi_clk_btn = page.get_by_test_id("midi-clock-control")
            if midi_clk_btn.count() > 0 and midi_clk_btn.is_visible():
                midi_clk_btn.click()
                page.wait_for_timeout(300)
                res_midi = page.evaluate(DOM_AUDIT_JS)
                assert res_midi["violations"] == [], f"MIDI Clock popover violations: {res_midi['violations']}"
                page.screenshot(path=str(ARTIFACTS / "10_midi_clock_popover.png"), full_page=False)
                backdrop = page.locator(".recording-prefs-backdrop").first
                if backdrop.count() > 0 and backdrop.is_visible():
                    backdrop.click()
                else:
                    page.keyboard.press("Escape")
                page.wait_for_timeout(200)

            # 11. Project Manager & DawDialogHost visual/layout audit
            page.locator("button.project-action").first.click()
            page.wait_for_timeout(400)
            res_proj = page.evaluate(DOM_AUDIT_JS)
            assert res_proj["violations"] == [], f"Project Manager violations: {res_proj['violations']}"

            # Stage 4A moved project deletion into the row's "More actions" menu.
            current_row = page.locator(".project-manager-row.current").first
            current_row.locator(".project-more-btn").click()
            res_row_menu = page.evaluate(DOM_AUDIT_JS)
            assert res_row_menu["violations"] == [], f"Project row menu violations: {res_row_menu['violations']}"
            current_row.locator(".project-row-menu").get_by_role("menuitem", name="Delete").click()
            page.get_by_test_id("daw-dialog-cancel").wait_for(timeout=3000)
            res_dialog = page.evaluate(DOM_AUDIT_JS)
            assert res_dialog["violations"] == [], f"DawDialogHost violations: {res_dialog['violations']}"
            dialog_metrics = page.evaluate(
                """() => {
                    const cancel = document.querySelector('[data-testid="daw-dialog-cancel"]');
                    const confirm = document.querySelector('[data-testid="daw-dialog-confirm"]');
                    if (!cancel || !confirm) return null;
                    const cr = cancel.getBoundingClientRect();
                    const ok = confirm.getBoundingClientRect();
                    const overlaps = !(cr.right <= ok.left || ok.right <= cr.left || cr.bottom <= ok.top || ok.bottom <= cr.top);
                    return {
                        cancel: { w: cr.width, h: cr.height, left: cr.left, right: cr.right, top: cr.top, bottom: cr.bottom },
                        confirm: { w: ok.width, h: ok.height, left: ok.left, right: ok.right, top: ok.top, bottom: ok.bottom },
                        overlaps,
                        viewportW: window.innerWidth,
                        viewportH: window.innerHeight,
                    };
                }"""
            )
            assert dialog_metrics is not None
            assert dialog_metrics["cancel"]["w"] > 40 and dialog_metrics["cancel"]["h"] > 20
            assert dialog_metrics["confirm"]["w"] > 40 and dialog_metrics["confirm"]["h"] > 20
            assert not dialog_metrics["overlaps"], f"DawDialog buttons overlap: {dialog_metrics}"
            assert dialog_metrics["confirm"]["right"] <= dialog_metrics["viewportW"]
            assert dialog_metrics["confirm"]["bottom"] <= dialog_metrics["viewportH"]
            page.screenshot(path=str(ARTIFACTS / "11_project_manager_and_dialog.png"), full_page=False)
            page.get_by_test_id("daw-dialog-cancel").click()

            assert native_dialogs == [], f"Unexpected native browser dialogs fired: {native_dialogs}"
            browser.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=5)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait(timeout=5)
