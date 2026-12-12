import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from openace.desktop import desktop_error_html, desktop_splash_html
from tests.browser_utils import default_browser_executable

ROOT = Path(__file__).resolve().parent.parent
ARTIFACTS = ROOT / "artifacts/e2e_screenshots/desktop_chrome_qa"

PYWEBVIEW_CONTROL_MOCK = """
window.__openaceWindowState = { minimized: false, maximized: false };
window.__openaceWindowCalls = [];
window.pywebview = {
  api: {
    current_window_state() {
      return Promise.resolve({ ok: true, ...window.__openaceWindowState, frameless: true });
    },
    minimize_current_window() {
      window.__openaceWindowCalls.push('minimize');
      window.__openaceWindowState.minimized = true;
      return Promise.resolve({ ok: true, ...window.__openaceWindowState, frameless: true });
    },
    toggle_maximize_current_window() {
      window.__openaceWindowCalls.push('toggle');
      window.__openaceWindowState.maximized = !window.__openaceWindowState.maximized;
      if (window.__openaceWindowState.maximized) window.__openaceWindowState.minimized = false;
      return Promise.resolve({ ok: true, ...window.__openaceWindowState, frameless: true });
    },
    close_current_window() {
      window.__openaceWindowCalls.push('close');
      return Promise.resolve({ ok: true, closed: true, frameless: true });
    },
    open_window() { return Promise.resolve({ ok: true }); },
    close_window() { return Promise.resolve({ ok: true }); },
    set_title() { return Promise.resolve({ ok: true }); },
  },
};
"""


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _wait_health(base: str) -> None:
    deadline = time.time() + 10
    while time.time() < deadline:
        try:
            if httpx.get(f"{base}/api/health", timeout=0.5).status_code == 200:
                return
        except Exception:
            time.sleep(0.1)
    raise RuntimeError("server did not start")


def _start_server(tmp_path: Path) -> tuple[subprocess.Popen, str]:
    port = _free_port()
    env = os.environ.copy()
    env["OPENACE_DATA_DIR"] = str(tmp_path / "data")
    env["OPENACE_PORT"] = str(port)
    server = subprocess.Popen(
        [sys.executable, "-m", "openace.server.app"],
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
        dragRegions: document.querySelectorAll('.transport-bar .pywebview-drag-region').length,
        icons: document.querySelectorAll('.transport-bar .openace-mark').length,
        titleDisplay: getComputedStyle(document.querySelector('.desktop-window-title') || document.body).display,
      }
    })()""")


def test_desktop_splash_and_error_pages_render_without_overflow():
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path(os.environ.get("OPENACE_CHROME") or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    with playwright.sync_playwright() as p:
        browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox"])
        try:
            pages = [
                ("splash_loading", desktop_splash_html()),
                ("splash_error", desktop_error_html("backend <boom>\n traceback details", "data/logs/openace.log")),
            ]
            for name, html in pages:
                page = browser.new_page(viewport={"width": 720, "height": 520})
                page.set_content(html)
                metrics = page.evaluate("""(() => ({
                  horizontalOverflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
                  dragRegion: Boolean(document.querySelector('.openace-splash-hero.pywebview-drag-region')),
                  closeInsideDrag: Boolean(document.querySelector('.pywebview-drag-region .splash-close')),
                  errorOutsideDrag: Boolean(document.querySelector('.pywebview-drag-region .splash-error')),
                }))()""")
                assert metrics == {
                    "horizontalOverflow": 0,
                    "dragRegion": True,
                    "closeInsideDrag": False,
                    "errorOutsideDrag": False,
                }, metrics
                page.screenshot(path=str(ARTIFACTS / f"{name}.png"), full_page=True)
                page.close()
        finally:
            browser.close()


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_frameless_desktop_chrome_controls_and_compact_layout(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path(os.environ.get("OPENACE_CHROME") or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")
    server, base = _start_server(tmp_path)
    try:
        project = httpx.post(f"{base}/api/projects", json={"title": "Desktop Chrome QA"}).json()
        assert project["id"]
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox"])
            ARTIFACTS.mkdir(parents=True, exist_ok=True)
            try:
                for width, height, label in [(1400, 900, "wide"), (1120, 800, "narrow"), (1060, 720, "minimum")]:
                    page = browser.new_page(viewport={"width": width, "height": height})
                    page.add_init_script(PYWEBVIEW_CONTROL_MOCK)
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
                        page.wait_for_function("window.__openaceWindowCalls.join(',') === 'minimize'")
                        page.locator(".desktop-window-control-maximize").click()
                        page.wait_for_function("document.querySelector('.desktop-window-controls')?.dataset.maximized === 'true'")
                        page.locator(".desktop-window-control-maximize").click()
                        page.wait_for_function("document.querySelector('.desktop-window-controls')?.dataset.maximized === 'false'")
                        page.locator(".desktop-window-drag-fill").first.dblclick()
                        page.wait_for_function("window.__openaceWindowCalls.filter(call => call === 'toggle').length === 3")
                        page.locator(".desktop-window-control-close").click()
                        page.wait_for_function("window.__openaceWindowCalls.includes('close')")
                        assert page.evaluate("window.__openaceWindowCalls") == [
                            "minimize", "toggle", "toggle", "toggle", "close",
                        ]
                    assert errors == [], errors
                    page.close()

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
    chrome = Path(os.environ.get("OPENACE_CHROME") or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")
    log_dir = tmp_path / "data" / "logs"
    log_dir.mkdir(parents=True)
    (log_dir / "openace.log").write_text("桌面运行日志 UTF-8\nsecond runtime line\n", encoding="utf-8")
    server, base = _start_server(tmp_path)
    try:
        httpx.post(f"{base}/api/projects", json={"title": "Desktop Subwindow QA"})
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox"])
            try:
                page = browser.new_page(viewport={"width": 720, "height": 620})
                page.add_init_script(PYWEBVIEW_CONTROL_MOCK)
                page.goto(f"{base}/?desktop=1&window=jobs&chrome=frameless", wait_until="networkidle")
                page.wait_for_selector(".oa-desktop-subwindow-chrome .desktop-window-control-close", timeout=5000)
                assert page.locator(".oa-subwindow-topbar").count() == 0
                assert page.locator(".oa-desktop-subwindow-chrome .openace-mark").count() == 1
                assert page.locator(".oa-desktop-subwindow-chrome .pywebview-drag-region").count() >= 2
                page.screenshot(path=str(ARTIFACTS / "frameless_jobs_subwindow.png"), full_page=True)
                page.locator(".desktop-window-control-close").click()
                page.wait_for_function("window.__openaceWindowCalls.includes('close')")
                page.close()

                setup = browser.new_page(viewport={"width": 720, "height": 680})
                setup.add_init_script(PYWEBVIEW_CONTROL_MOCK)
                setup.goto(f"{base}/?desktop=1&window=setup&chrome=frameless", wait_until="networkidle")
                setup.wait_for_selector(".sys-log-view-btn", timeout=8000)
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
                setup.screenshot(path=str(ARTIFACTS / "frameless_setup_runtime_log.png"), full_page=True)
                setup.close()
            finally:
                browser.close()
    finally:
        server.kill()
        server.wait(timeout=5)
