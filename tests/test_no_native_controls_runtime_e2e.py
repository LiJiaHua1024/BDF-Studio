"""Layer 4 Runtime DOM & Computed-Style Audit for Native Browser Controls.

Boots the real BDF Studio backend serving the production frontend bundle,
navigates across the main DAW shell, Creative Media Library, Project Manager,
and opens the custom confirmation dialog, verifying via live `getComputedStyle()`
that:
  1. Zero visible native `<audio>`, `<progress>`, `<meter>`, `<details>`, `<summary>`,
     `<dialog>`, `<input type="number|range|checkbox|radio|color|file">`, or `<select>`
     escape outside `.oa-*` DAW primitive wrappers.
  2. Zero visible `<button>` elements fall back to browser-native default styling
     (`appearance !== 'none'` or browser gray buttonface `rgb(239, 239, 239)`).
  3. Zero native `window.confirm/alert/prompt` dialogs fire on destructive actions;
     instead `[data-testid="daw-dialog-cancel"]` renders inside `DawDialogHost`.
"""

import os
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
from tests.browser_utils import default_browser_executable

ROOT = Path(__file__).resolve().parent.parent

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


def _local_base_url(port: int) -> str:
    return urlunparse(("http", f"127.0.0.1:{port}", "", "", "", ""))


def wait_health(base: str):
    deadline = time.time() + 12
    while time.time() < deadline:
        try:
            if httpx.get(f"{base}/api/health", timeout=0.5).status_code == 200:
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

    data = tmp_path / "data"
    source = tmp_path / "audit-sample.wav"
    sr = 22050
    t = np.arange(sr) / sr
    sf.write(str(source), 0.15 * np.sin(2 * np.pi * 440 * t), sr, subtype="PCM_24")

    project = Project(title="Native Control Audit")
    track = Track(name="Audio 1", type=TrackType.AUDIO)
    track.clips.append(AudioClip(path=str(source), start_ticks=0, duration_ticks=960))
    project.tracks.append(track)
    ProjectStore(data / "projects").save(project)

    port = 8869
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
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox"])
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            native_dialogs = []
            page.on("dialog", lambda d: (native_dialogs.append(d.message), d.dismiss()))

            page.goto(base + "/?qa=native-audit", wait_until="networkidle")
            page.wait_for_timeout(800)

            res_main = page.evaluate(DOM_AUDIT_JS)
            assert res_main["checkedButtons"] > 10
            assert res_main["violations"] == [], f"Main workspace violations: {res_main['violations']}"

            lib_btn = page.locator("button[data-studio-tab='library'], .studio-dock-tab[data-tab='library']").first
            if lib_btn.count() > 0:
                lib_btn.click()
                page.wait_for_timeout(500)
                res_lib = page.evaluate(DOM_AUDIT_JS)
                assert res_lib["violations"] == [], f"Media Library violations: {res_lib['violations']}"

            proj_btn = page.locator("button.project-action").first
            if proj_btn.count() > 0:
                proj_btn.click()
                page.wait_for_timeout(400)
                res_proj = page.evaluate(DOM_AUDIT_JS)
                assert res_proj["violations"] == [], f"Project Manager violations: {res_proj['violations']}"

                del_btn = page.locator(".project-manager-row.current button[title='Delete project']").first
                if del_btn.count() > 0:
                    del_btn.click()
                    page.get_by_test_id("daw-dialog-cancel").wait_for(timeout=3000)
                    res_dialog = page.evaluate(DOM_AUDIT_JS)
                    assert res_dialog["violations"] == [], f"DawDialogHost violations: {res_dialog['violations']}"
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
