import os
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from tests.browser_utils import (
    default_browser_executable,
    dismiss_first_run_welcome,
    loopback_auth_headers,
)

ROOT = Path(__file__).resolve().parent.parent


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
def test_lane_aligned_track_headers_and_preserved_controls(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(tmp_path / "data")
    env["BDF_STUDIO_PORT"] = "8827"
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = "http://127.0.0.1:8827"
    try:
        wait_health(base)
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            page = browser.new_page(viewport={"width": 1400, "height": 900})
            dismiss_first_run_welcome(page)
            errors = []
            page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
            page.goto(base, wait_until="networkidle")
            page.wait_for_timeout(500)
            for label in ["+ MIDI", "+ BGM", "+ Vocal", "+ MIDI", "+ BGM"]:
                page.locator('button[aria-label="Add track"]').click()
                page.locator('.rail-menu-item', has_text=label).click()
                page.wait_for_timeout(90)

            page.locator(".voice-library-toggle").click()
            page.wait_for_selector(".voice-library-popover", timeout=3000)

            alignment = page.evaluate(
                """() => {
                  const cards = [...document.querySelectorAll('.track-card')].map(x => x.getBoundingClientRect())
                  const rowZero = document.querySelector('.arrangement-view').getBoundingClientRect().top + 24 + 31
                  return {
                    heights: cards.map(x => x.height),
                    deltas: cards.slice(0, 6).map((x, i) => (x.top + x.height / 2) - (rowZero + i * 62)),
                    overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
                  }
                }"""
            )
            assert len(alignment["heights"]) == 6
            assert all(height == 62 for height in alignment["heights"])
            assert max(abs(delta) for delta in alignment["deltas"]) <= 1
            assert alignment["overflow"] == 0
            geometry = page.evaluate(
                """() => ({
                  popoverLeft: document.querySelector('.voice-library-popover').getBoundingClientRect().left,
                  popoverTop: document.querySelector('.voice-library-popover').getBoundingClientRect().top,
                  scrollTop: document.querySelector('.tracks-scroll').getBoundingClientRect().top,
                  scrollHeight: document.querySelector('.tracks-scroll').getBoundingClientRect().height,
                  firstCardTop: document.querySelector('.track-card').getBoundingClientRect().top,
                  arrangementTop: document.querySelector('.arrangement-view').getBoundingClientRect().top,
                })"""
            )
            assert geometry["popoverLeft"] >= 68
            assert geometry["popoverTop"] >= 40
            assert geometry["scrollHeight"] >= 120
            assert abs(geometry["firstCardTop"] - (geometry["arrangementTop"] + 24)) <= 1.5
            page.locator('button[aria-label="Close voice library"]').click()

            # The newest audio/BGM lane is selected after creation, which intentionally
            # collapses the score editor and expands the arrangement. Return to the
            # vocal lane before checking the scroll-synced compact arrangement state.
            page.locator('.track-card').first.locator('.track-name').click()
            page.wait_for_timeout(220)
            page.evaluate("document.querySelector('.arrangement-view').scrollTop = 35")
            page.wait_for_timeout(160)
            sync = page.evaluate(
                """() => ({
                  arrangement: document.querySelector('.arrangement-view').scrollTop,
                  transform: document.querySelector('.tracks-lane-inner').style.transform,
                  cards: [...document.querySelectorAll('.track-card')].slice(0, 3).map(x => x.getBoundingClientRect().top + x.getBoundingClientRect().height / 2),
                  rowZero: document.querySelector('.arrangement-view').getBoundingClientRect().top + 24 + 31,
                })"""
            )
            assert sync["arrangement"] > 0
            assert sync["transform"] == f"translateY({-sync['arrangement']}px)"
            assert abs(sync["cards"][0] - (sync["rowZero"] - sync["arrangement"])) <= 1
            page.evaluate("document.querySelector('.arrangement-view').scrollTop = 0")
            page.wait_for_timeout(100)
            wheel_before = page.evaluate("document.querySelector('.arrangement-view').scrollTop")
            page.locator('.tracks-scroll').hover()
            page.mouse.wheel(0, 20)
            page.wait_for_timeout(160)
            assert page.evaluate("document.querySelector('.arrangement-view').scrollTop") > wheel_before
            page.mouse.wheel(0, -40)
            page.wait_for_timeout(160)
            assert page.evaluate("document.querySelector('.arrangement-view').scrollTop") == 0

            def current_project():
                summary = httpx.get(f"{base}/api/projects", headers=loopback_auth_headers()).json()[0]
                return httpx.get(f"{base}/api/projects/{summary['id']}", headers=loopback_auth_headers()).json()

            first = page.locator('.track-card').first
            first.hover()
            first.locator('.track-mute').click()
            page.wait_for_timeout(900)
            project = current_project()
            assert project["tracks"][0]["mute"] is True

            second = page.locator('.track-card').nth(1)
            second.hover()
            assert second.locator('.track-solo').evaluate("el => Number(getComputedStyle(el).opacity)") == 1
            assert second.locator('.track-fx').evaluate("el => Number(getComputedStyle(el).opacity)") == 1
            second.locator('.track-solo').click()
            page.wait_for_timeout(900)
            project = current_project()
            assert project["tracks"][1]["solo"] is True
            second.hover()
            second.locator('.track-fx').click()
            page.wait_for_selector('.mixer-panel', timeout=3000)
            page.keyboard.press('m')
            page.wait_for_timeout(200)

            second.click(button="right")
            page.wait_for_selector('.track-context-menu')
            page.locator('.track-context-menu input[aria-label="Track volume"]').evaluate("el => { const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set; setter.call(el, '0.42'); el.dispatchEvent(new Event('input', { bubbles: true })) }")
            page.wait_for_timeout(900)
            project = current_project()
            assert project["tracks"][1]["volume"] == pytest.approx(0.42)
            assert page.locator('.track-context-menu input[aria-label="Track pan"]').count() == 1
            assert not errors, errors[:3]
            browser.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=5)
        except subprocess.TimeoutExpired:
            server.kill()
