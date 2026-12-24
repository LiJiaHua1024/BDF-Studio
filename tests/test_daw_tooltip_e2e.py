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


def _unused_port() -> int:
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


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_custom_daw_tooltip_replaces_native_title_and_restores_on_leave_or_click(tmp_path: Path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path(os.environ.get("BDF_STUDIO_CHROME") or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    port = _unused_port()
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
    try:
        _wait_health(base)
        httpx.post(f"{base}/api/projects", json={"title": "Tooltip QA"}, headers=loopback_auth_headers()).raise_for_status()
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            try:
                page = browser.new_page(viewport={"width": 1360, "height": 860})
                errors: list[str] = []
                page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
                page.on("pageerror", lambda err: errors.append(str(err)))

                page.goto(base, wait_until="networkidle")
                page.wait_for_selector(".transport-bar", timeout=10000)

                # 1. Hovering a transport control with a shortcut stashes native title synchronously
                #    and renders our custom .bdf-tooltip with a styled <kbd> shortcut pill.
                loop_btn = page.locator(".loop-toggle").first
                original_title = loop_btn.get_attribute("title") or ""
                assert original_title, "loop toggle should expose a title"
                loop_btn.hover()

                # Native title is stripped while hovered so Chromium/WebView2 cannot show the white OS tooltip.
                assert loop_btn.get_attribute("title") is None
                assert loop_btn.get_attribute("data-bdf-title-stash") == original_title

                tip = page.locator(".bdf-tooltip.is-ready")
                tip.wait_for(state="visible", timeout=2000)
                tip_text = (tip.text_content() or "").strip()
                assert "Loop" in tip_text or "循环" in tip_text
                assert tip.locator(".bdf-tooltip-kbd").count() == 1
                box = tip.bounding_box()
                assert box is not None
                assert box["x"] >= 4 and box["x"] + box["width"] <= 1356
                assert box["y"] >= 4 and box["y"] + box["height"] <= 856

                # 2. Clicking immediately dismisses the tooltip and restores native title in DOM
                #    so automation/accessibility queries still see [title="..."], even across
                #    post-click reflow pointerover events while the pointer stays stationary.
                loop_btn.click()
                page.wait_for_timeout(120)
                assert page.locator(".bdf-tooltip").count() == 0
                assert loop_btn.get_attribute("title") == original_title
                assert loop_btn.get_attribute("data-bdf-title-stash") is None
                loop_btn.dispatch_event("pointerover", {"pointerType": "mouse"})
                assert loop_btn.get_attribute("title") == original_title
                assert loop_btn.get_attribute("data-bdf-title-stash") is None

                # 3. Hovering a disabled button (e.g. Undo when history is empty) ALSO suppresses
                #    its native title and shows the custom tooltip.
                disabled_handle = page.locator("button[disabled][title]").first.element_handle()
                assert disabled_handle is not None
                disabled_title = disabled_handle.get_attribute("title") or ""
                dbox = disabled_handle.bounding_box()
                assert dbox is not None
                page.mouse.move(dbox["x"] + dbox["width"] / 2, dbox["y"] + dbox["height"] / 2)
                assert disabled_handle.get_attribute("title") is None
                assert disabled_handle.get_attribute("data-bdf-title-stash") == disabled_title
                tip.wait_for(state="visible", timeout=2000)
                assert (tip.text_content() or "").strip()

                # 4. Moving to neutral area dismisses tooltip and restores all stashed titles.
                page.mouse.move(4, 4)
                page.wait_for_timeout(120)
                assert page.locator(".bdf-tooltip").count() == 0
                assert page.locator("[data-bdf-title-stash]").count() == 0
                assert disabled_handle.get_attribute("title") == disabled_title
                assert not errors, errors[:5]
            finally:
                browser.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=5)
        except subprocess.TimeoutExpired:
            server.kill()
