import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from tests.browser_utils import default_browser_executable, loopback_auth_headers, open_studio_tab

ROOT = Path(__file__).resolve().parent.parent
ARTIFACTS = ROOT / "artifacts/e2e_screenshots/desktop_chrome_qa"

TAURI_CONTROL_MOCK = """
window.__bdfStudioWindowState = { minimized: false, maximized: false };
window.__bdfStudioWindowCalls = [];
window.__TAURI__ = {
  core: {
    invoke(cmd, args) {
      if (cmd === 'get_desktop_token') return Promise.resolve('desktop-chrome-e2e-token');
      if (cmd === 'desktop_window_state') {
        return Promise.resolve({ ok: true, ...window.__bdfStudioWindowState, frameless: true });
      }
      if (cmd === 'desktop_minimize') {
        window.__bdfStudioWindowCalls.push('minimize');
        window.__bdfStudioWindowState.minimized = true;
        return Promise.resolve({ ok: true, ...window.__bdfStudioWindowState, frameless: true });
      }
      if (cmd === 'desktop_toggle_maximize') {
        window.__bdfStudioWindowCalls.push('toggle');
        window.__bdfStudioWindowState.maximized = !window.__bdfStudioWindowState.maximized;
        if (window.__bdfStudioWindowState.maximized) window.__bdfStudioWindowState.minimized = false;
        return Promise.resolve({ ok: true, ...window.__bdfStudioWindowState, frameless: true });
      }
      if (cmd === 'desktop_close') {
        window.__bdfStudioWindowCalls.push('close');
        return Promise.resolve({ ok: true, closed: true, frameless: true });
      }
      if (cmd === 'desktop_open_subwindow') return Promise.resolve(true);
      if (cmd === 'desktop_close_subwindow' || cmd === 'desktop_set_title' || cmd === 'desktop_start_dragging' || cmd === 'desktop_set_dirty' || cmd === 'desktop_ack_close_prompt') {
        return Promise.resolve({ ok: true });
      }
      if (cmd === 'desktop_resolve_close') {
        const action = args && args.action;
        window.__bdfStudioWindowCalls.push(`resolve:${action}`);
        return Promise.resolve({ ok: true, closed: action !== 'cancel', cancelled: action === 'cancel' });
      }
      if (cmd === 'desktop_open_file_dialog' || cmd === 'desktop_open_folder_dialog' || cmd === 'desktop_save_file_dialog') {
        return Promise.resolve({ ok: true, canceled: true, paths: [], path: null });
      }
      if (cmd === 'desktop_reveal_path') {
        return Promise.resolve({ ok: true, path: args && args.path, mode: 'select' });
      }
      return Promise.resolve(null);
    },
  },
};
document.addEventListener('dblclick', (event) => {
  const el = event.target;
  if (!(el instanceof Element)) return;
  if (!el.closest('[data-tauri-drag-region]')) return;
  if (el.closest('button, input, select, textarea, a, [role="button"], [role="combobox"], .desktop-window-controls')) return;
  window.__TAURI__.core.invoke('desktop_toggle_maximize');
});
"""


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _wait_health(base: str) -> None:
    deadline = time.time() + 30
    with httpx.Client(trust_env=False, timeout=3.0) as client:
        while time.time() < deadline:
            try:
                if client.get(f"{base}/api/health").status_code == 200:
                    return
            except Exception:
                time.sleep(0.1)
    raise RuntimeError("server did not start")


def _start_server(tmp_path: Path) -> tuple[subprocess.Popen, str]:
    port = _free_port()
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(tmp_path / "data")
    env["BDF_STUDIO_PORT"] = str(port)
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


def _layout_metrics(page) -> dict:
    return page.evaluate("""(() => {
      const transport = document.querySelector('.transport-bar')
      return {
        topOverflow: transport ? transport.scrollWidth - transport.clientWidth : 999,
        horizontalOverflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
        transportHeight: transport ? Math.round(transport.getBoundingClientRect().height) : 999,
        controls: document.querySelectorAll('.transport-bar .desktop-window-control').length,
        brands: document.querySelectorAll('.transport-bar .desktop-window-brand').length,
        dragRegions: document.querySelectorAll('.transport-bar [data-tauri-drag-region]').length,
        icons: document.querySelectorAll('.transport-bar .bdf-mark').length,
        titleDisplay: getComputedStyle(document.querySelector('.desktop-window-title') || document.body).display,
      }
    })()""")


def _open_setup_disclosure(page, content_selector: str) -> None:
    """Stage 4A moved runtime logs and setup commands into collapsed Setup disclosures."""
    disclosure = page.locator(f".sys-diag-panel .sys-diag-details:has({content_selector})").first
    disclosure.wait_for(state="attached", timeout=8000)
    if disclosure.get_attribute("data-open") != "true":
        disclosure.locator("> .bdf-disclosure-summary").click()
    page.locator(f".sys-diag-panel {content_selector}").first.wait_for(timeout=5000)


def test_desktop_splash_and_error_pages_render_without_overflow():
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    splash_html = (ROOT / "src-tauri" / "splash" / "index.html").read_text(encoding="utf-8")
    with playwright.sync_playwright() as p:
        browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
        try:
            page = browser.new_page(viewport={"width": 720, "height": 520})
            page.set_content(splash_html)
            metrics = page.evaluate("""(() => ({
              horizontalOverflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
              hasCard: Boolean(document.querySelector('.splash-card')),
              hasDragbar: Boolean(document.querySelector('.splash-dragbar')),
              hasCloseBtn: Boolean(document.querySelector('.splash-close-btn')),
            }))()""")
            assert metrics == {
                "horizontalOverflow": 0,
                "hasCard": True,
                "hasDragbar": True,
                "hasCloseBtn": True,
            }, metrics
            page.screenshot(path=str(ARTIFACTS / "splash_loading.png"), full_page=True)
            page.close()
        finally:
            browser.close()


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_frameless_desktop_chrome_controls_and_compact_layout(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")
    server, base = _start_server(tmp_path)
    try:
        project = httpx.post(f"{base}/api/projects", json={"title": "Desktop Chrome QA"}, headers=loopback_auth_headers()).json()
        assert project["id"]
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            ARTIFACTS.mkdir(parents=True, exist_ok=True)
            try:
                for width, height, label in [(1400, 900, "wide"), (1120, 800, "narrow"), (1060, 720, "minimum")]:
                    page = browser.new_page(viewport={"width": width, "height": height})
                    page.add_init_script(TAURI_CONTROL_MOCK)
                    errors = []
                    page.on("console", lambda message, errs=errors: errs.append(message.text) if message.type == "error" else None)
                    page.goto(f"{base}/?desktop=1&chrome=frameless", wait_until="networkidle")
                    page.wait_for_selector(".transport-bar .desktop-window-control-close", timeout=5000)
                    page.wait_for_timeout(350)
                    metrics = _layout_metrics(page)
                    assert metrics["topOverflow"] == 0, metrics
                    assert metrics["horizontalOverflow"] == 0, metrics
                    assert metrics["transportHeight"] <= 42, metrics
                    assert metrics["controls"] == 3, metrics
                    assert metrics["brands"] == 1, metrics
                    assert metrics["dragRegions"] >= 2, metrics
                    assert metrics["icons"] >= 1, metrics
                    if label in {"narrow", "minimum"}:
                        assert metrics["titleDisplay"] == "none", metrics
                    page.screenshot(path=str(ARTIFACTS / f"frameless_{label}.png"), full_page=True)
                    if label == "wide":
                        page.locator(".desktop-window-control-minimize").click()
                        page.wait_for_function("window.__bdfStudioWindowCalls.join(',') === 'minimize'")
                        page.locator(".desktop-window-control-maximize").click()
                        page.wait_for_function("document.querySelector('.desktop-window-controls')?.dataset.maximized === 'true'")
                        page.locator(".desktop-window-control-maximize").click()
                        page.wait_for_function("document.querySelector('.desktop-window-controls')?.dataset.maximized === 'false'")
                        page.locator(".desktop-window-control-close").click()
                        page.wait_for_function("window.__bdfStudioWindowCalls.includes('close')")
                        assert page.evaluate("window.__bdfStudioWindowCalls") == [
                            "minimize", "toggle", "toggle", "close",
                        ]
                    assert errors == [], errors
                    page.close()

                wide_loudness = browser.new_page(viewport={"width": 1920, "height": 900})
                wide_loudness.add_init_script(TAURI_CONTROL_MOCK)
                wide_loudness.goto(f"{base}/?desktop=1&chrome=frameless", wait_until="networkidle")
                wide_loudness.wait_for_selector(".transport-loudness-pill", timeout=5000)
                wide_loudness.wait_for_timeout(250)
                wide_geometry = wide_loudness.evaluate("""(() => {
                  const pill = document.querySelector('.transport-loudness-pill')
                  const center = document.querySelector('.transport-center')
                  return {
                    visible: pill && getComputedStyle(pill).display !== 'none' && pill.getBoundingClientRect().width > 0,
                    pillRight: pill ? pill.getBoundingClientRect().right : 0,
                    centerLeft: center ? center.getBoundingClientRect().left : 0,
                  }
                })()""")
                assert wide_geometry["visible"] is True, wide_geometry
                assert wide_geometry["pillRight"] < wide_geometry["centerLeft"], wide_geometry
                wide_loudness.set_viewport_size({"width": 1280, "height": 900})
                wide_loudness.wait_for_timeout(150)
                compact_geometry = wide_loudness.evaluate("""(() => {
                  const pill = document.querySelector('.transport-loudness-pill')
                  const center = document.querySelector('.transport-center')
                  return {
                    visible: Boolean(pill && getComputedStyle(pill).display !== 'none' && pill.getBoundingClientRect().width > 0),
                    pillRight: pill ? pill.getBoundingClientRect().right : 0,
                    centerLeft: center ? center.getBoundingClientRect().left : 0,
                  }
                })()""")
                assert compact_geometry["visible"] is True, compact_geometry
                assert compact_geometry["pillRight"] < compact_geometry["centerLeft"], compact_geometry
                wide_loudness.set_viewport_size({"width": 1200, "height": 900})
                wide_loudness.wait_for_timeout(150)
                assert not wide_loudness.locator(".transport-loudness-pill").is_visible()
                wide_loudness.close()

                native = browser.new_page(viewport={"width": 1120, "height": 800})
                native.goto(f"{base}/?desktop=1&chrome=native", wait_until="networkidle")
                native.wait_for_selector(".transport-bar", timeout=5000)
                native.wait_for_timeout(250)
                assert native.locator(".desktop-window-controls").count() == 0
                assert native.locator(".desktop-window-brand").count() == 0
                assert native.locator(".brand.v2-brand").count() == 1
                native_metrics = _layout_metrics(native)
                assert native_metrics["topOverflow"] == 0, native_metrics
                assert native_metrics["horizontalOverflow"] == 0, native_metrics
                native.close()

                chinese = browser.new_page(viewport={"width": 1120, "height": 800})
                # Frameless chrome only renders inside Tauri since 36ca9b89 hardened desktopBridge against URL spoofing.
                chinese.add_init_script(TAURI_CONTROL_MOCK)
                chinese.goto(f"{base}/?desktop=1&chrome=frameless&lang=zh", wait_until="networkidle")
                chinese.wait_for_selector("button[aria-label='关闭窗口']", timeout=5000)
                chinese.close()
            finally:
                browser.close()
    finally:
        server.kill()
        server.wait(timeout=5)


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_frameless_subwindow_chrome_replaces_legacy_close_topbar(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")
    log_dir = tmp_path / "data" / "logs"
    log_dir.mkdir(parents=True)
    (log_dir / "bdf-studio.log").write_text("桌面运行日志 UTF-8\nsecond runtime line\n", encoding="utf-8")
    server, base = _start_server(tmp_path)
    try:
        httpx.post(f"{base}/api/projects", json={"title": "Desktop Subwindow QA"}, headers=loopback_auth_headers())
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            try:
                page = browser.new_page(viewport={"width": 720, "height": 620})
                page.add_init_script(TAURI_CONTROL_MOCK)
                page.goto(f"{base}/?desktop=1&window=jobs&chrome=frameless", wait_until="networkidle")
                page.wait_for_selector(".bdf-desktop-subwindow-chrome .desktop-window-control-close", timeout=5000)
                assert page.locator(".bdf-subwindow-topbar").count() == 0
                assert page.locator(".bdf-desktop-subwindow-chrome .bdf-mark").count() == 1
                assert page.locator(".bdf-desktop-subwindow-chrome [data-tauri-drag-region]").count() >= 2
                page.screenshot(path=str(ARTIFACTS / "frameless_jobs_subwindow.png"), full_page=True)
                page.locator(".desktop-window-control-close").click()
                page.wait_for_function("window.__bdfStudioWindowCalls.includes('close')")
                page.close()

                setup = browser.new_page(viewport={"width": 720, "height": 680})
                setup.add_init_script(TAURI_CONTROL_MOCK)
                setup.goto(f"{base}/?desktop=1&window=setup&chrome=frameless", wait_until="networkidle")
                _open_setup_disclosure(setup, ".sys-log-view-btn")
                assert setup.locator(".sys-log-open-dir-btn").count() == 1
                setup.locator(".sys-log-view-btn").click()
                setup.wait_for_selector(".sys-runtime-log-content", timeout=5000)
                assert "桌面运行日志 UTF-8" in setup.locator(".sys-runtime-log-content").inner_text()
                setup_metrics = setup.evaluate("""(() => ({
                  horizontalOverflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
                  logButtons: document.querySelectorAll('.sys-log-btn').length,
                }))()""")
                assert setup_metrics["horizontalOverflow"] == 0, setup_metrics
                assert setup_metrics["logButtons"] == 2, setup_metrics
                assert setup.locator(".sys-log-copy-btn").count() == 1
                setup.screenshot(path=str(ARTIFACTS / "frameless_setup_runtime_log.png"), full_page=True)
                setup.close()
            finally:
                browser.close()
    finally:
        server.kill()
        server.wait(timeout=5)








@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_desktop_setup_update_hint_is_bilingual_and_nonblocking(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")
    server, base = _start_server(tmp_path)
    try:
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            try:
                page = browser.new_page(viewport={"width": 720, "height": 680})
                page.add_init_script(TAURI_CONTROL_MOCK)
                update_payload = '{"status":"update_available","current_version":"0.2.1","latest_version":"0.3.0","html_url":"https://github.com/LiJiaHua1024/BDF-Studio/releases/tag/v0.3.0","checked_at":1}'
                idle_payload = '{"status":"idle","current_version":"0.2.1","latest_version":null,"html_url":null,"checked_at":null}'
                update_methods = []

                def fulfill_update(route):
                    update_methods.append(route.request.method)
                    route.fulfill(
                        status=200,
                        content_type="application/json",
                        body=update_payload if route.request.method == "POST" else idle_payload,
                    )

                page.route("**/api/system/update-check*", fulfill_update)
                started = time.time()
                page.goto(f"{base}/?desktop=1&window=setup&chrome=frameless&lang=zh", wait_until="networkidle")
                page.wait_for_selector(".sys-update-card", timeout=8000)
                assert time.time() - started < 8
                assert "POST" not in update_methods, "opening Setup must not contact GitHub before the manual check"
                page.locator(".sys-update-check-btn").click()
                page.wait_for_function("document.querySelector('.sys-update-card')?.textContent?.includes('0.3.0')", timeout=3000)
                text = page.locator(".sys-update-card").inner_text()
                assert "BDF Studio 0.2.1" in text
                assert "发现新版本 0.3.0" in text
                primary_action = page.locator(".sys-update-card [data-testid='sys-update-primary-btn']")
                assert primary_action.inner_text().strip() == "前往下载页"
                assert primary_action.get_attribute("href") == "https://github.com/LiJiaHua1024/BDF-Studio/releases/tag/v0.3.0"
                assert primary_action.get_attribute("target") == "_blank"
                recheck_btn = page.locator(".sys-update-card button[aria-label='重新检查']")
                assert recheck_btn.count() == 1
                page.close()
            finally:
                browser.close()
    finally:
        server.kill()
        server.wait(timeout=5)


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_desktop_update_modal_survives_sse_download_progress_envelope(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")
    server, base = _start_server(tmp_path)
    try:
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            try:
                page = browser.new_page(viewport={"width": 1280, "height": 820})
                sse_hook = TAURI_CONTROL_MOCK + """
(() => {
  try { localStorage.setItem('bdf_studio_first_run_template_welcome_dismissed', '1'); } catch {}
  const OrigEventSource = window.EventSource;
  window.__bdfTestEventSources = [];
  window.EventSource = function(url, init) {
    const es = new OrigEventSource(url, init);
    window.__bdfTestEventSources.push(es);
    return es;
  };
  window.EventSource.CONNECTING = OrigEventSource.CONNECTING;
  window.EventSource.OPEN = OrigEventSource.OPEN;
  window.EventSource.CLOSED = OrigEventSource.CLOSED;
})();
"""
                page.add_init_script(sse_hook)
                base_update = {
                    "status": "update_available",
                    "current_version": "0.1.3",
                    "latest_version": "0.2.0",
                    "tag_name": "v0.2.0",
                    "html_url": "https://github.com/LiJiaHua1024/BDF-Studio/releases/tag/v0.2.0",
                    "published_at": "2027-01-02T09:00:00Z",
                    "release_notes": "## 0.2.0\n- Migrated Windows installer to Inno Setup 7",
                    "asset_name": "BDFStudio-Setup-x64.exe",
                    "asset_url": "https://github.com/LiJiaHua1024/BDF-Studio/releases/download/v0.2.0/BDFStudio-Setup-x64.exe",
                    "asset_size": 453747916,
                    "asset_sha256": "0" * 64,
                    "can_auto_install": True,
                    "auto_check": True,
                    "ignored_version": None,
                    "is_ignored": False,
                    "checked_at": 1,
                    "error": None,
                    "download": {
                        "status": "idle",
                        "version": None,
                        "file_name": None,
                        "file_path": None,
                        "downloaded_bytes": 0,
                        "total_bytes": 0,
                        "speed_bps": 0,
                        "eta_seconds": None,
                        "threads": 0,
                        "active_source": None,
                        "error_code": None,
                        "error": None,
                        "required_bytes": None,
                        "available_bytes": None,
                        "has_cached_installer": False,
                    },
                }
                probing_update = {
                    **base_update,
                    "download": {**base_update["download"], "status": "probing", "version": "0.2.0"},
                }
                downloading_update = {
                    **base_update,
                    "download": {
                        **base_update["download"],
                        "status": "downloading",
                        "version": "0.2.0",
                        "downloaded_bytes": 136124375,
                        "total_bytes": 453747916,
                        "speed_bps": 10485760,
                        "eta_seconds": 30,
                        "threads": 6,
                        "active_source": "gh-proxy.org",
                    },
                }

                page.route(
                    "**/api/system/update-check*",
                    lambda route: route.fulfill(
                        status=200,
                        content_type="application/json",
                        body=json.dumps(base_update),
                    ),
                )
                page.route(
                    "**/api/system/update/download",
                    lambda route: route.fulfill(
                        status=200,
                        content_type="application/json",
                        body=json.dumps(probing_update),
                    ),
                )

                page.goto(f"{base}/?desktop=1&chrome=frameless&lang=zh", wait_until="networkidle")
                page.wait_for_selector("[data-testid='dock-version-trigger']", timeout=10000)

                # Open Inspector drawer via Dock AI tab trigger and switch to the Setup ("环境") tab.
                page.locator(".bdf-studio-dock-center button").nth(3).click()
                page.locator("nav[role='tablist'] button[role='tab']", has_text="环境").click()
                page.wait_for_selector("[data-testid='sys-update-primary-btn']", timeout=5000)
                primary_btn = page.locator("[data-testid='sys-update-primary-btn']")
                assert primary_btn.inner_text().strip() == "立即更新"
                primary_btn.click()

                modal = page.locator("[data-testid='update-modal']")
                modal.wait_for(state="visible", timeout=5000)
                assert "v0.1.3 → v0.2.0" in modal.inner_text()
                modal.locator("button", has_text="下载更新").click()
                page.wait_for_function(
                    "document.querySelector(\"[data-testid='update-modal']\")?.textContent?.includes('正在选择最快下载源')",
                    timeout=5000,
                )

                # Dispatch a real backend EventBus SSE envelope ({type, time, payload}) on the active EventSource.
                envelope_json = json.dumps({
                    "type": "system_update",
                    "time": 1798882900.0,
                    "payload": downloading_update,
                })
                dispatched = page.evaluate(
                    """(raw) => {
                      const sources = window.__bdfTestEventSources || [];
                      if (!sources.length) return false;
                      for (const es of sources) {
                        es.dispatchEvent(new MessageEvent('system_update', { data: raw }));
                      }
                      return true;
                    }""",
                    envelope_json,
                )
                assert dispatched is True
                page.wait_for_function(
                    "document.querySelector(\"[data-testid='update-modal']\")?.textContent?.includes('10.0 MB/s')",
                    timeout=5000,
                )
                modal_text = modal.inner_text()
                assert "v0.1.3 → v0.2.0" in modal_text
                assert "Inno Setup 7" in modal_text
                assert "暂停" in modal_text
                assert "后台下载" in modal_text

                # Setup card stays synchronized with download progress and exposes a "查看进度" button.
                card_text = page.locator(".sys-update-card").inner_text()
                assert "正在下载 0.2.0 30%" in card_text
                assert page.locator("[data-testid='sys-update-primary-btn']").inner_text().strip() == "查看进度"

                # Even with the right Studio Drawer open, the version/progress trigger stays anchored at bottom-left.
                modal.locator("button", has_text="后台下载").click()
                ver_box = page.locator("[data-testid='dock-version-trigger']").bounding_box()
                dock_box = page.locator(".bdf-studio-dock-center").bounding_box()
                assert ver_box is not None and dock_box is not None
                assert ver_box["x"] <= 28, f"expected version trigger anchored at bottom-left, got x={ver_box['x']}"
                assert dock_box["x"] - (ver_box["x"] + ver_box["width"]) >= 40, (
                    f"expected clear separation between bottom-left trigger and centered dock: {ver_box} vs {dock_box}"
                )
                page.close()
            finally:
                browser.close()
    finally:
        server.kill()
        server.wait(timeout=5)


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_desktop_transport_project_import_uses_native_open_dialog(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")
    server, base = _start_server(tmp_path)
    try:
        project = httpx.post(f"{base}/api/projects", json={"title": "Native Import QA"}, headers=loopback_auth_headers()).json()
        assert project["id"]
        native_mock = TAURI_CONTROL_MOCK + """
(() => {
  const origInvoke = window.__TAURI__.core.invoke;
  window.__TAURI__.core.invoke = (cmd, args) => {
    if (cmd === 'desktop_open_file_dialog') {
      const payload = (args && args.payload) || {};
      window.__bdfStudioWindowCalls.push(`open:${(payload.file_types || []).join('|')}`);
      return Promise.resolve({ ok: true, canceled: false, paths: ['/tmp/native-import.mid'], path: '/tmp/native-import.mid' });
    }
    return origInvoke(cmd, args);
  };
})();
"""
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            try:
                page = browser.new_page(viewport={"width": 1400, "height": 900}, locale="en-US")
                page.add_init_script(native_mock)
                import_requests = []

                def fulfill_import(route):
                    request = route.request
                    import_requests.append({
                        "token": request.headers.get("x-bdf-studio-desktop-token"),
                        "payload": request.post_data_json,
                    })
                    route.fulfill(status=200, content_type="application/json", body=__import__('json').dumps(project))

                page.route("**/api/desktop/import/project", fulfill_import)
                page.goto(f"{base}/?desktop=1&chrome=frameless", wait_until="networkidle")
                page.wait_for_selector(".import-menu-button", timeout=8000)
                page.locator(".import-menu-button").click()
                page.get_by_role("menuitem", name="MIDI / MusicXML").click()
                page.wait_for_timeout(300)
                assert import_requests, "desktop project import POST was not issued"
                assert import_requests[0]["token"] == "desktop-chrome-e2e-token"
                assert import_requests[0]["payload"]["path"] == "/tmp/native-import.mid"
                assert import_requests[0]["payload"]["kind"] == "midi"
                calls = page.evaluate("window.__bdfStudioWindowCalls")
                assert any(call.startswith("open:") and "*.mid" in call for call in calls), calls
                page.close()
            finally:
                browser.close()
    finally:
        server.kill()
        server.wait(timeout=5)


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_desktop_export_button_uses_native_save_dialog_and_reveal(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")
    server, base = _start_server(tmp_path)
    try:
        project = httpx.post(f"{base}/api/projects", json={"title": "Native Export QA"}, headers=loopback_auth_headers()).json()
        assert project["id"]
        native_mock = TAURI_CONTROL_MOCK + """
(() => {
  const origInvoke = window.__TAURI__.core.invoke;
  window.__TAURI__.core.invoke = (cmd, args) => {
    if (cmd === 'desktop_save_file_dialog') {
      const payload = (args && args.payload) || {};
      window.__bdfStudioWindowCalls.push(`save:${payload.save_filename}`);
      return Promise.resolve({ ok: true, canceled: false, paths: ['/tmp/native-export'], path: '/tmp/native-export' });
    }
    if (cmd === 'desktop_reveal_path') {
      const path = args && args.path;
      window.__bdfStudioWindowCalls.push(`reveal:${path}`);
      return Promise.resolve({ ok: true, path, mode: 'select' });
    }
    return origInvoke(cmd, args);
  };
})();
"""
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            try:
                page = browser.new_page(viewport={"width": 1400, "height": 900}, locale="en-US")
                page.add_init_script(native_mock)
                export_requests = []

                def fulfill_export(route):
                    request = route.request
                    export_requests.append({
                        "token": request.headers.get("x-bdf-studio-desktop-token"),
                        "payload": request.post_data_json,
                    })
                    route.fulfill(
                        status=200,
                        content_type="application/json",
                        body='{"ok":true,"path":"/tmp/native-export.wav","file_name":"native-export.wav","size":1234}',
                    )

                page.route("**/api/desktop/export", fulfill_export)
                page.goto(f"{base}/?desktop=1&chrome=frameless&lang=en", wait_until="networkidle")
                page.wait_for_selector(".transport-bar", timeout=8000)
                open_studio_tab(page, "export")
                page.locator("button.export-button", has_text="WAV").click()
                page.wait_for_selector(".desktop-export-result", timeout=5000)
                assert export_requests, "desktop export POST was not issued"
                assert export_requests[0]["token"] == "desktop-chrome-e2e-token"
                assert export_requests[0]["payload"]["target_path"] == "/tmp/native-export.wav"
                assert export_requests[0]["payload"]["fmt"] == "wav"
                assert "save:Native Export QA.wav" in page.evaluate("window.__bdfStudioWindowCalls")
                page.locator(".desktop-export-result button").click()
                page.wait_for_function("window.__bdfStudioWindowCalls.includes('reveal:/tmp/native-export.wav')", timeout=3000)
                page.close()
            finally:
                browser.close()
    finally:
        server.kill()
        server.wait(timeout=5)


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_desktop_template_package_import_export_use_native_dialogs_and_token(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")
    server, base = _start_server(tmp_path)
    try:
        project = httpx.post(f"{base}/api/projects", json={"title": "Native Template QA"}, headers=loopback_auth_headers()).json()
        saved = httpx.post(f"{base}/api/projects/{project['id']}/templates", json={"name": "Native Template", "description": "desktop", "tags": ["desktop"]}, headers=loopback_auth_headers())
        assert saved.status_code == 200, saved.text
        native_mock = TAURI_CONTROL_MOCK + """
(() => {
  const origInvoke = window.__TAURI__.core.invoke;
  window.__TAURI__.core.invoke = (cmd, args) => {
    if (cmd === 'desktop_open_file_dialog') {
      const payload = (args && args.payload) || {};
      window.__bdfStudioWindowCalls.push(`open:${(payload.file_types || []).join('|')}`);
      return Promise.resolve({ ok: true, canceled: false, paths: ['/tmp/native-template.bdf-template.zip'], path: '/tmp/native-template.bdf-template.zip' });
    }
    if (cmd === 'desktop_save_file_dialog') {
      const payload = (args && args.payload) || {};
      window.__bdfStudioWindowCalls.push(`save:${payload.save_filename}:${(payload.file_types || []).join('|')}`);
      return Promise.resolve({ ok: true, canceled: false, paths: ['/tmp/native-template'], path: '/tmp/native-template' });
    }
    return origInvoke(cmd, args);
  };
})();
"""
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            try:
                page = browser.new_page(viewport={"width": 1400, "height": 900}, locale="en-US")
                page.add_init_script(native_mock)
                export_requests = []
                import_requests = []

                def fulfill_export(route):
                    request = route.request
                    export_requests.append({"token": request.headers.get("x-bdf-studio-desktop-token"), "payload": request.post_data_json})
                    route.fulfill(status=200, content_type="application/json", body=json.dumps({"path": "/tmp/native-template.bdf-template.zip", "file_name": "native-template.bdf-template.zip", "bytes": 123, "sha256": "0" * 64}))

                def fulfill_import(route):
                    request = route.request
                    import_requests.append({"token": request.headers.get("x-bdf-studio-desktop-token"), "payload": request.post_data_json})
                    route.fulfill(status=200, content_type="application/json", body=json.dumps({"id": "template_imported", "name": "Native Template", "imported_from_package": True}))

                page.route("**/api/desktop/export/template", fulfill_export)
                page.route("**/api/desktop/import/template", fulfill_import)
                page.goto(f"{base}/?desktop=1&chrome=frameless", wait_until="networkidle")
                page.wait_for_selector("button.project-action", timeout=8000)
                page.locator("button.project-action").click()
                # Stage 4A split the project manager into Projects / Templates tabs.
                page.locator(".project-manager-tab", has_text="Templates").click()
                row = page.locator(".template-library-row", has_text="Native Template")
                row.wait_for(timeout=5000)
                row.locator(".template-export-button").click()
                page.wait_for_timeout(350)
                assert export_requests, "desktop template export POST was not issued"
                assert export_requests[0]["token"] == "desktop-chrome-e2e-token"
                assert export_requests[0]["payload"]["target_path"] == "/tmp/native-template.bdf-template.zip"
                assert export_requests[0]["payload"]["template_id"] == saved.json()["id"]

                page.locator(".template-import-button").click()
                page.wait_for_timeout(350)
                assert import_requests, "desktop template import POST was not issued"
                assert import_requests[0]["token"] == "desktop-chrome-e2e-token"
                assert import_requests[0]["payload"] == {"path": "/tmp/native-template.bdf-template.zip"}
                calls = page.evaluate("window.__bdfStudioWindowCalls")
                assert any(call.startswith("save:Native Template.bdf-template.zip:") and "*.zip" in call for call in calls), calls
                assert any(call.startswith("open:") and "*.zip" in call for call in calls), calls
                page.close()
            finally:
                browser.close()
    finally:
        server.kill()
        server.wait(timeout=5)


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_desktop_dirty_close_modal_cancel_save_and_discard_paths(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")
    server, base = _start_server(tmp_path)
    try:
        project = httpx.post(f"{base}/api/projects", json={"title": "Close Handshake QA"}, headers=loopback_auth_headers()).json()
        assert project["id"]

        def open_page(browser, lang="en"):
            page = browser.new_page(viewport={"width": 1400, "height": 860})
            page.add_init_script(TAURI_CONTROL_MOCK)
            lang_query = f"&lang={lang}" if lang else ""
            page.goto(f"{base}/?desktop=1&chrome=frameless{lang_query}", wait_until="networkidle")
            page.wait_for_selector(".title-input", timeout=8000)
            page.wait_for_function("typeof window.__bdfStudioCloseRequested === 'function'", timeout=5000)
            return page

        def wait_saved_title(expected: str, timeout: float = 4.0) -> None:
            deadline = time.time() + timeout
            with httpx.Client(trust_env=False, timeout=2.0) as client:
                while time.time() < deadline:
                    if client.get(f"{base}/api/projects/{project['id']}").json()["title"] == expected:
                        return
                    time.sleep(0.05)
            raise AssertionError(f"project title did not reach {expected!r}")

        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            try:
                clean = open_page(browser)
                assert clean.evaluate("window.__bdfStudioCloseRequested()") is True
                clean.wait_for_function("window.__bdfStudioWindowCalls.includes('resolve:close')", timeout=3000)
                assert clean.locator(".desktop-close-modal").count() == 0
                clean.close()

                cancel = open_page(browser)
                cancel.locator(".title-input").fill("Cancelled dirty title")
                assert cancel.evaluate("window.__bdfStudioCloseRequested()") is True
                cancel.wait_for_selector(".desktop-close-modal", timeout=3000)
                assert "unsaved changes" in cancel.locator(".desktop-close-modal").inner_text().lower()
                cancel.locator(".desktop-close-modal .bdf-btn:not(.primary):not(.danger)").last.click()
                cancel.wait_for_function("window.__bdfStudioWindowCalls.includes('resolve:cancel')", timeout=3000)
                cancel.wait_for_selector(".desktop-close-modal", state="detached", timeout=3000)
                wait_saved_title("Cancelled dirty title")
                cancel.close()

                chinese = open_page(browser, lang="zh")
                chinese.locator(".title-input").fill("中文关闭标题")
                assert chinese.evaluate("window.__bdfStudioCloseRequested()") is True
                chinese.wait_for_selector(".desktop-close-modal", timeout=3000)
                modal_text = chinese.locator(".desktop-close-modal").inner_text()
                assert "未保存的更改" in modal_text
                assert "保存并退出" in modal_text
                assert "不保存退出" in modal_text
                assert "取消" in modal_text
                chinese.keyboard.press("Escape")
                chinese.wait_for_function("window.__bdfStudioWindowCalls.includes('resolve:cancel')", timeout=3000)
                wait_saved_title("中文关闭标题")
                chinese.close()

                save = open_page(browser)
                save.locator(".title-input").fill("Saved close title")
                assert save.evaluate("window.__bdfStudioCloseRequested()") is True
                save.wait_for_selector(".desktop-close-modal", timeout=3000)
                save.locator(".desktop-close-modal .bdf-btn.primary").click()
                save.wait_for_function("window.__bdfStudioWindowCalls.filter(call => call === 'resolve:close').length >= 1", timeout=5000)
                deadline = time.time() + 4
                saved_title = ""
                while time.time() < deadline:
                    saved_title = httpx.get(f"{base}/api/projects/{project['id']}", headers=loopback_auth_headers()).json()["title"]
                    if saved_title == "Saved close title":
                        break
                    time.sleep(0.05)
                assert saved_title == "Saved close title"
                save.close()

                discard = open_page(browser)
                discard.locator(".title-input").fill("Discarded close title")
                assert discard.evaluate("window.__bdfStudioCloseRequested()") is True
                discard.wait_for_selector(".desktop-close-modal", timeout=3000)
                discard.locator(".desktop-close-modal .bdf-btn.danger").click()
                discard.wait_for_function("window.__bdfStudioWindowCalls.includes('resolve:exit')", timeout=3000)
                discard.wait_for_timeout(350)
                assert httpx.get(f"{base}/api/projects/{project['id']}", headers=loopback_auth_headers()).json()["title"] == "Saved close title"
                discard.close()
            finally:
                browser.close()
    finally:
        server.kill()
        server.wait(timeout=5)


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_desktop_zh_setup_no_overflow_titlebar_dblclick_and_copyable_logs(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")
    log_dir = tmp_path / "data" / "logs"
    log_dir.mkdir(parents=True)
    (log_dir / "bdf-studio.log").write_text("Runtime log line A\nRuntime log line B\n", encoding="utf-8")
    server, base = _start_server(tmp_path)
    try:
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            try:
                page = browser.new_page(viewport={"width": 1440, "height": 900})
                page.add_init_script(TAURI_CONTROL_MOCK)
                page.goto(f"{base}/?desktop=1&chrome=frameless&lang=zh-CN", wait_until="networkidle")
                page.wait_for_selector("header.transport-bar .desktop-window-controls", timeout=8000)

                welcome_close = page.locator(".first-run-welcome-close")
                if welcome_close.count() > 0 and welcome_close.first.is_visible():
                    welcome_close.first.click()
                    page.wait_for_selector(".first-run-welcome", state="detached", timeout=5000)

                chrome_info = page.evaluate("""(() => {
                  const brand = document.querySelector('.desktop-window-brand')
                  const fill = document.querySelector('.desktop-window-drag-fill')
                  const bar = document.querySelector('header.transport-bar')
                  const rect = bar.getBoundingClientRect()
                  let blank = null
                  const sampleYs = [Math.round(rect.top + rect.height / 2), Math.round(rect.top + 4)]
                  for (const y of sampleYs) {
                    for (let x = Math.floor(rect.left + rect.width * 0.55); x <= Math.floor(rect.right - 120); x += 6) {
                      const el = document.elementFromPoint(x, y)
                      if (!el) continue
                      if (el.closest('button, input, select, a, .daw-select-wrap, .transport-meter-wrap, .desktop-window-controls, .desktop-window-brand')) continue
                      blank = { x, y }
                      break
                    }
                    if (blank) break
                  }
                  return {
                    brandCursor: brand ? getComputedStyle(brand).cursor : null,
                    fillCursor: fill ? getComputedStyle(fill).cursor : null,
                    barCursor: bar ? getComputedStyle(bar).cursor : null,
                    blank,
                  }
                })()""")
                assert chrome_info["brandCursor"] == "default", chrome_info
                assert chrome_info["fillCursor"] == "default", chrome_info
                assert chrome_info["barCursor"] == "default", chrome_info
                assert chrome_info["blank"] is not None, chrome_info
                page.mouse.dblclick(float(chrome_info["blank"]["x"]), float(chrome_info["blank"]["y"]))
                page.wait_for_function("window.__bdfStudioWindowCalls.includes('toggle')", timeout=3000)

                page.locator(".studio-drawer-toggle").click()
                page.locator(".studio-drawer nav button", has_text="环境").first.click()
                page.wait_for_selector('.sys-diag-panel [data-catalog-install-id]', timeout=8000)

                overflow = page.evaluate("""(() => {
                  const bad = []
                  const targets = document.querySelectorAll(
                    '.transport-bar button, .sys-diag-panel button, .sys-diag-panel .sys-diag-status-chip, .sys-diag-panel .sys-diag-pill, .sys-diag-panel .sys-catalog-meta-pill'
                  )
                  for (const el of targets) {
                    const st = getComputedStyle(el)
                    if (st.display === 'none' || st.visibility === 'hidden') continue
                    const r = el.getBoundingClientRect()
                    if (r.width < 2 || r.height < 2) continue
                    if (el.scrollWidth > el.clientWidth + 2 || el.scrollHeight > el.clientHeight + 2) {
                      bad.push({ cls: el.className, text: (el.textContent || '').trim(), sw: el.scrollWidth, cw: el.clientWidth, sh: el.scrollHeight, ch: el.clientHeight })
                    }
                  }
                  return bad
                })()""")
                assert overflow == [], f"Unexpected zh-CN button/chip overflow: {overflow}"

                def assert_topbar_invariants(label: str) -> None:
                    topbar = page.evaluate("""(() => {
                      const isVisible = el => {
                        const st = getComputedStyle(el)
                        if (st.display === 'none' || st.visibility === 'hidden' || Number(st.opacity) === 0) return false
                        const r = el.getBoundingClientRect()
                        return r.width >= 2 && r.height >= 2
                      }
                      const emptyButtons = []
                      const clippedButtons = []
                      for (const btn of document.querySelectorAll('header.transport-bar button')) {
                        if (!isVisible(btn)) continue
                        if (btn.scrollWidth > btn.clientWidth + 2 || btn.scrollHeight > btn.clientHeight + 2) {
                          clippedButtons.push({
                            cls: btn.className,
                            text: (btn.innerText || btn.textContent || '').trim(),
                            sw: btn.scrollWidth,
                            cw: btn.clientWidth,
                            sh: btn.scrollHeight,
                            ch: btn.clientHeight,
                          })
                        }
                        if (btn.classList.contains('save-state')) {
                          const dot = btn.querySelector('.save-dot')
                          if (dot && isVisible(dot)) continue
                        }
                        const text = (btn.innerText || btn.textContent || '').trim()
                        const visibleSvg = Array.from(btn.querySelectorAll('svg')).some(svg => {
                          const st = getComputedStyle(svg)
                          if (st.display === 'none' || st.visibility === 'hidden') return false
                          const r = svg.getBoundingClientRect()
                          return r.width >= 6 && r.height >= 6
                        })
                        if (!text && !visibleSvg) {
                          emptyButtons.push({ cls: btn.className, aria: btn.getAttribute('aria-label') || '' })
                        }
                      }
                      const controls = Array.from(
                        document.querySelectorAll(
                          'header.transport-bar button, header.transport-bar input, header.transport-bar .position-readout, header.transport-bar .desktop-window-brand'
                        )
                      ).filter(isVisible)
                      const overlaps = []
                      for (let i = 0; i < controls.length; i += 1) {
                        const a = controls[i]
                        const ra = a.getBoundingClientRect()
                        for (let j = i + 1; j < controls.length; j += 1) {
                          const b = controls[j]
                          if (a.contains(b) || b.contains(a)) continue
                          const rb = b.getBoundingClientRect()
                          if (ra.left < rb.right - 1 && ra.right > rb.left + 1 && ra.top < rb.bottom - 1 && ra.bottom > rb.top + 1) {
                            overlaps.push({
                              a: a.className || a.tagName,
                              aRect: [Math.round(ra.left), Math.round(ra.right)],
                              b: b.className || b.tagName,
                              bRect: [Math.round(rb.left), Math.round(rb.right)],
                            })
                          }
                        }
                      }
                      return { emptyButtons, clippedButtons, overlaps }
                    })()""")
                    assert topbar["emptyButtons"] == [], f"[{label}] Empty top-bar buttons: {topbar['emptyButtons']}"
                    assert topbar["clippedButtons"] == [], f"[{label}] Clipped top-bar buttons: {topbar['clippedButtons']}"
                    assert topbar["overlaps"] == [], f"[{label}] Overlapping top-bar controls: {topbar['overlaps']}"

                assert_topbar_invariants("1440x900")
                page.set_viewport_size({"width": 1920, "height": 1080})
                page.wait_for_timeout(120)
                assert_topbar_invariants("1920x1080")
                page.set_viewport_size({"width": 1028, "height": 779})
                page.wait_for_timeout(120)
                assert_topbar_invariants("1028x779")
                page.set_viewport_size({"width": 1440, "height": 900})
                page.wait_for_timeout(120)

                # Expand runtime log & Quick Setup Commands, verify right-click & Ctrl+C copyability
                _open_setup_disclosure(page, ".sys-log-view-btn")
                page.locator(".sys-log-view-btn").click()
                page.wait_for_selector(".sys-runtime-log-content", timeout=5000)
                assert page.locator(".sys-log-copy-btn").count() == 1
                _open_setup_disclosure(page, ".sys-diag-cmd-code")

                copy_state = page.evaluate("""(() => {
                  const logEl = document.querySelector('.sys-runtime-log-content')
                  const ctxEv = new MouseEvent('contextmenu', { bubbles: true, cancelable: true })
                  const allowed = logEl.dispatchEvent(ctxEv)
                  window.__bdfCopyDefaultPrevented = null
                  window.addEventListener('copy', e => { window.__bdfCopyDefaultPrevented = e.defaultPrevented }, { once: true })
                  const sel = window.getSelection()
                  sel.removeAllRanges()
                  const range = document.createRange()
                  range.selectNodeContents(logEl)
                  sel.addRange(range)
                  return {
                    userSelect: getComputedStyle(logEl).userSelect,
                    contextMenuAllowed: allowed,
                    selected: sel.toString().trim(),
                  }
                })()""")
                assert copy_state["userSelect"] == "text", copy_state
                assert copy_state["contextMenuAllowed"] is True, copy_state
                assert "Runtime log line A" in copy_state["selected"], copy_state
                page.keyboard.press("Control+c")
                page.wait_for_timeout(120)
                after = page.evaluate("() => ({ sel: window.getSelection()?.toString().trim() || '', prevented: window.__bdfCopyDefaultPrevented })")
                assert "Runtime log line A" in after["sel"], after
                assert after["prevented"] is False, after
            finally:
                browser.close()
    finally:
        server.kill()
        server.wait(timeout=5)
