from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from bdf_studio.core.project_store import ProjectStore
from tests.browser_utils import default_browser_executable

ROOT = Path(__file__).resolve().parent.parent


def _wait_health(base: str) -> None:
    deadline = time.time() + 20
    while time.time() < deadline:
        try:
            if httpx.get(f"{base}/api/health", timeout=2.5).status_code == 200:
                return
        except Exception:
            time.sleep(0.1)
    raise RuntimeError("server did not start")


def _wait_for(predicate, timeout: float = 8.0, interval: float = 0.12, message: str = "condition timed out"):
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


def test_desktop_splash_and_error_html_css_matches_bdf_splash_container():
    splash_html = (ROOT / "src-tauri" / "splash" / "index.html").read_text(encoding="utf-8")
    assert "BDF Studio" in splash_html
    assert ".splash-card" in splash_html
    assert ".bdf_studio-splash" not in splash_html


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_round10_desktop_splash_layout_numeric_inputs_and_handoff_blur_race(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path(os.environ.get("BDF_STUDIO_CHROME") or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    data = tmp_path / "data"
    store = ProjectStore(data / "projects")
    project = store.create("Round 10 E2E QA")
    handoff_dir = tmp_path / "handoff target"
    handoff_dir.mkdir()

    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(data)
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    env["BDF_STUDIO_PORT"] = str(port)

    stdout_path = tmp_path / f"server-{port}.stdout.log"
    stderr_path = tmp_path / f"server-{port}.stderr.log"
    stdout = open(stdout_path, "w", encoding="utf-8")
    stderr = open(stderr_path, "w", encoding="utf-8")
    from bdf_studio.core.platform_utils import subprocess_no_window_kwargs

    server = subprocess.Popen(
        [sys.executable, "-m", "bdf_studio.server.app"],
        cwd=ROOT,
        env=env,
        stdout=stdout,
        stderr=stderr,
        **subprocess_no_window_kwargs(),
    )
    base = f"http://127.0.0.1:{port}"
    try:
        _wait_health(base)
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            try:
                # 1. Verify Tauri splash layout is flex-centered (W10-05)
                splash_html = (ROOT / "src-tauri" / "splash" / "index.html").read_text(encoding="utf-8")
                splash_page = browser.new_page(viewport={"width": 720, "height": 520})
                splash_page.set_content(splash_html)
                splash_layout = splash_page.evaluate("""(() => {
                    const body = document.body
                    const card = document.querySelector('.splash-card')
                    if (!body || !card) return null
                    const style = getComputedStyle(body)
                    const box = card.getBoundingClientRect()
                    return {
                        display: style.display,
                        alignItems: style.alignItems,
                        justifyContent: style.justifyContent,
                        cardCenterX: box.left + box.width / 2,
                    }
                })()""")
                assert splash_layout is not None
                assert splash_layout["display"] == "flex"
                assert splash_layout["alignItems"] == "center"
                assert splash_layout["justifyContent"] == "center"
                assert abs(splash_layout["cardCenterX"] - 360) < 40, splash_layout
                splash_page.close()

                # 2. Verify live UI regressions in desktop Chromium (W10-07, W10-09, W10-13)
                context = browser.new_context(viewport={"width": 1360, "height": 880})
                page = context.new_page()
                page.add_init_script("localStorage.setItem('bdf_studio_ui_locale', 'en')")
                page.goto(f"{base}/?round10-qa={time.time()}&lang=en", wait_until="networkidle")
                page.wait_for_selector(".arrangement-view canvas", timeout=7000)

                # W10-07: TransportBar Tempo BPM preserves partial decimal typing ("128.5")
                tempo = page.get_by_label("Tempo BPM", exact=True)
                tempo.dblclick()
                tempo.press("Backspace")
                tempo.press_sequentially("128.5", delay=20)
                tempo.press("Enter")
                _wait_for(
                    lambda: abs(httpx.get(f"{base}/api/projects/{project.id}", timeout=1).json().get("bpm", 0) - 128.5) < 1e-3,
                    message="Tempo BPM decimal typing '128.5' did not persist",
                )

                # W10-09: Mixer unified Parametric EQ Freq & mid Q accept clearing and multi-digit / fractional entry
                page.get_by_label("Toggle mixer", exact=True).click()
                page.wait_for_selector(".mixer-panel", timeout=4000)
                page.get_by_title("Master insert effects", exact=True).click()
                page.wait_for_selector(".mixer-fx-drawer", timeout=4000)
                page.locator(".mixer-fx-drawer .fx-eq-expand-btn").click()
                freq_input = page.get_by_label("mid frequency", exact=True)
                freq_input.dblclick()
                freq_input.select_text()
                freq_input.press("Backspace")
                freq_input.press_sequentially("500", delay=20)
                freq_input.press("Enter")
                q_input = page.get_by_label("mid Q", exact=True)
                q_input.click()
                q_input.select_text()
                q_input.press("Backspace")
                q_input.press_sequentially("0.5", delay=20)
                q_input.press("Enter")
                _wait_for(
                    lambda: (
                        httpx.get(f"{base}/api/projects/{project.id}", timeout=1).json()["master_effects"][0]["eq3"]["mid"]["frequency_hz"] == 500
                        and abs(httpx.get(f"{base}/api/projects/{project.id}", timeout=1).json()["master_effects"][0]["eq3"]["mid"]["q"] - 0.5) < 1e-3
                    ),
                    message="Mixer EQ3 mid frequency '500' and mid Q '0.5' did not persist",
                )

                # W10-13: Editing Handoff folder and immediately clicking Enable toggle preserves both
                page.locator(".studio-drawer-toggle").click()
                page.wait_for_selector(".v2-drawer-tabs", timeout=4000)
                page.locator(".v2-drawer-tabs button", has_text="Export").click()
                page.wait_for_selector("[data-testid='handoff-panel']", timeout=5000)
                page.locator("[data-testid='handoff-expand-toggle']").click()
                page.wait_for_selector("[data-testid='handoff-directory-input']", timeout=4000)
                folder_input = page.locator("[data-testid='handoff-directory-input']")
                folder_input.fill(str(handoff_dir))
                page.locator("[data-testid='handoff-enabled-toggle']").click()
                _wait_for(
                    lambda: (
                        (st := httpx.get(f"{base}/api/handoff/status", timeout=1).json())["settings"]["enabled"] is True
                        and st["settings"]["directory"] == str(handoff_dir)
                    ),
                    message="Clicking Enable toggle immediately after typing handoff directory lost enabled state",
                )
            finally:
                browser.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=5)
        except Exception:
            server.kill()
        stdout.close()
        stderr.close()
