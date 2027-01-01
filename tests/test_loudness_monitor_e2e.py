import os
import re
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from bdf_studio.core.models import MidiClip, MidiNote, Project, Track, TrackType
from bdf_studio.core.project_store import ProjectStore
from tests.browser_utils import default_browser_executable, loopback_auth_headers

ROOT = Path(__file__).resolve().parent.parent
PORT = 8927


def wait_health(base: str):
    deadline = time.time() + 10
    while time.time() < deadline:
        try:
            if httpx.get(f"{base}/api/health", timeout=0.5, headers=loopback_auth_headers()).status_code == 200:
                return
        except Exception:
            time.sleep(0.1)
    raise RuntimeError("server did not start")


def metric_value(text: str, label: str) -> float | None:
    match = re.search(rf"(?:^|\s){re.escape(label)}\s+(-\d+(?:\.\d)?)", text or "")
    return float(match.group(1)) if match else None


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_realtime_loudness_monitor_topbar_popup_reset_and_chromium_browser(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    data = tmp_path / "data"
    project = Project(title="M3.3 Loudness QA", bpm=120, ppq=480)
    keys = project.add_track(Track(name="Keys", type=TrackType.MIDI, volume=0.9))
    for start in range(0, 7680, 1920):
        keys.midi_clips.append(MidiClip(
            start_ticks=start,
            duration_ticks=1920,
            notes=[
                MidiNote(start_ticks=0, duration_ticks=1680, pitch=57, velocity=100),
                MidiNote(start_ticks=0, duration_ticks=1680, pitch=64, velocity=96),
                MidiNote(start_ticks=240, duration_ticks=1440, pitch=69, velocity=92),
            ],
        ))
    ProjectStore(data / "projects").save(project)

    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(data)
    env["BDF_STUDIO_PORT"] = str(PORT)
    env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
    server = subprocess.Popen(
        [sys.executable, "-m", "bdf_studio.server.app"],
        cwd=ROOT,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    base = f"http://127.0.0.1:{PORT}"
    errors: list[str] = []

    def attach_error_probes(page, label: str):
        page.on("console", lambda message: errors.append(f"{label} console: {message.text}") if message.type == "error" else None)
        page.on("pageerror", lambda error: errors.append(f"{label} pageerror: {error}"))
        page.on(
            "requestfailed",
            lambda request: errors.append(f"{label} request failed: {request.url}")
            if "ERR_ABORTED" not in str(request.failure or "").upper() and "/api/events" not in request.url
            else None,
        )

    def wait_metric(page, selector: str, label: str, timeout: float = 5.0) -> float:
        deadline = time.time() + timeout
        last = ""
        while time.time() < deadline:
            try:
                last = transport_text(page) if selector == ".transport-loudness-pill" else page.locator(selector).inner_text(timeout=500)
                value = metric_value(last, label)
                if value is not None and value > -80:
                    return value
            except Exception:
                pass
            page.wait_for_timeout(100)
        raise AssertionError(f"{label} did not become a finite loudness value in {selector}; last={last!r}")

    def open_mixer_loudness(page):
        if page.locator(".mixer-panel").count() == 0:
            page.get_by_label("Toggle mixer", exact=True).click()
        page.wait_for_selector(".mixer-panel", timeout=4000)
        if page.locator(".loudness-panel").count() == 0:
            page.locator(".loudness-toggle").click()
        page.wait_for_selector(".loudness-panel", timeout=3000)

    def transport_text(page) -> str:
        # Stage 4A split the pill into separate <em>label</em><b>value</b> metrics ("I" and "TP");
        # join each label with its value so the readings parse like the mixer's "I -23.0" text.
        return page.locator(".transport-loudness-pill").evaluate(
            "pill => [...pill.querySelectorAll('.transport-loudness-metric')]"
            ".map(metric => `${metric.querySelector('em')?.textContent || ''} ${metric.querySelector('b')?.textContent || ''}`)"
            ".join('\\n')"
        )

    try:
        wait_health(base)
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            context = browser.new_context(viewport={"width": 1400, "height": 900}, locale="en-US")
            page = context.new_page()
            attach_error_probes(page, "main")
            page.goto(base + "/?qa=m33-loudness", wait_until="networkidle")
            page.wait_for_selector(".arrangement-view canvas", timeout=7000)
            page.wait_for_selector(".transport-loudness-pill", timeout=3000)
            assert "−∞" in transport_text(page)
            assert page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth") == 0
            transport_geometry = page.evaluate("""() => {
              const visible = element => element && getComputedStyle(element).display !== 'none' && element.getBoundingClientRect().width > 0
              const pill = document.querySelector('.transport-loudness-pill')
              const center = document.querySelector('.transport-center')
              const right = document.querySelector('.transport-right')
              const firstRight = [...right.children].find(visible)
              return {
                pillRight: pill.getBoundingClientRect().right,
                centerLeft: center.getBoundingClientRect().left,
                centerRight: center.getBoundingClientRect().right,
                rightLeft: firstRight.getBoundingClientRect().left,
              }
            }""")
            assert transport_geometry["pillRight"] < transport_geometry["centerLeft"]
            assert transport_geometry["centerRight"] < transport_geometry["rightLeft"]

            page.get_by_label("Play", exact=True).click()
            transport_i = wait_metric(page, ".transport-loudness-pill", "I")
            transport_tp = wait_metric(page, ".transport-loudness-pill", "TP")
            assert -80 < transport_i < 6
            assert -80 < transport_tp < 12
            live_geometry = page.evaluate("""() => ({
              pillRight: document.querySelector('.transport-loudness-pill').getBoundingClientRect().right,
              centerLeft: document.querySelector('.transport-center').getBoundingClientRect().left,
              overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
            })""")
            assert live_geometry["pillRight"] < live_geometry["centerLeft"], live_geometry
            assert live_geometry["overflow"] == 0, live_geometry

            open_mixer_loudness(page)
            mixer_i = wait_metric(page, ".loudness-values", "I")
            mixer_m = wait_metric(page, ".loudness-values", "M")
            mixer_s = wait_metric(page, ".loudness-values", "S")
            mixer_tp = wait_metric(page, ".loudness-values", "TP≈")
            mixer_max = metric_value(page.locator(".loudness-values").inner_text(), "max")
            assert all(value is not None and value > -80 for value in [mixer_i, mixer_m, mixer_s, mixer_tp, mixer_max])
            assert abs(mixer_i - transport_i) < 3.0

            page.locator(".transport-loudness-pill").click()
            page.wait_for_timeout(180)
            assert "I −∞" in transport_text(page)
            wait_metric(page, ".transport-loudness-pill", "I", timeout=1.5)

            page.get_by_label("Pause", exact=True).click()
            page.locator(".transport-loudness-pill").click()
            page.wait_for_timeout(250)
            assert "I −∞" in transport_text(page)
            assert "TP −∞" in transport_text(page)
            assert "max −∞" in page.locator(".loudness-values").inner_text()

            page.get_by_label("Play", exact=True).click()
            wait_metric(page, ".transport-loudness-pill", "I")
            page.get_by_label("Pause", exact=True).click()
            page.locator(".loudness-head button").click()
            page.wait_for_timeout(250)
            assert "I −∞" in transport_text(page)
            assert "I −∞" in page.locator(".loudness-values").inner_text()

            popup = context.new_page()
            attach_error_probes(popup, "popup")
            popup.goto(base + f"/?window=mixer&project={project.id}&qa=m33-loudness-popup", wait_until="networkidle")
            popup.wait_for_selector(".mixer-panel", timeout=5000)
            if popup.locator(".loudness-panel").count() == 0:
                popup.locator(".loudness-toggle").click()
            popup.wait_for_selector(".loudness-panel", timeout=3000)
            assert "I −∞" in popup.locator(".loudness-values").inner_text()

            page.get_by_label("Play", exact=True).click()
            wait_metric(popup, ".loudness-values", "I")
            wait_metric(page, ".transport-loudness-pill", "I")
            page.wait_for_timeout(1500)
            popup_text = popup.locator(".loudness-values").inner_text()
            main_text = transport_text(page)
            popup_i = metric_value(popup_text, "I")
            main_i = metric_value(main_text, "I")
            assert popup_i is not None and main_i is not None
            assert abs(popup_i - main_i) < 1.0
            assert metric_value(popup_text, "TP≈") is not None

            page.get_by_label("Pause", exact=True).click()
            popup.locator(".loudness-head button").click()
            page.wait_for_timeout(500)
            assert "I −∞" in transport_text(page)
            assert "TP≈ −∞" in popup.locator(".loudness-values").inner_text()

            page.get_by_label("Back to start", exact=True).click()
            page.get_by_label("Play", exact=True).click()
            wait_metric(popup, ".loudness-values", "I")
            page.get_by_label("Pause", exact=True).click()
            undo_depth_before = int(page.locator('[data-testid="undo-button"]').get_attribute("data-undo-depth") or "0")
            project_before = httpx.get(f"{base}/api/projects/{project.id}", timeout=3, headers=loopback_auth_headers()).json()
            page.locator(".transport-loudness-pill").click()
            page.wait_for_timeout(500)
            assert "I −∞" in transport_text(page)
            assert "I −∞" in popup.locator(".loudness-values").inner_text()
            assert int(page.locator('[data-testid="undo-button"]').get_attribute("data-undo-depth") or "0") == undo_depth_before
            assert httpx.get(f"{base}/api/projects/{project.id}", timeout=3, headers=loopback_auth_headers()).json() == project_before

            without_channel = context.new_page()
            attach_error_probes(without_channel, "no-broadcast-channel")
            without_channel.add_init_script("Object.defineProperty(window, 'BroadcastChannel', { value: undefined, configurable: true })")
            without_channel.goto(base + f"/?window=mixer&project={project.id}&qa=m33-loudness-no-bc", wait_until="networkidle")
            without_channel.wait_for_selector(".mixer-panel", timeout=5000)
            if without_channel.locator(".loudness-panel").count() == 0:
                without_channel.locator(".loudness-toggle").click()
            without_channel.wait_for_selector(".loudness-panel", timeout=3000)
            without_channel.wait_for_timeout(400)
            assert "unavailable" in (without_channel.locator(".loudness-head span").text_content() or "")
            assert "I −∞" in without_channel.locator(".loudness-values").inner_text()

            zh = context.new_page()
            attach_error_probes(zh, "zh")
            zh.goto(base + "/?qa=m33-loudness-zh&lang=zh-CN", wait_until="networkidle")
            zh.wait_for_selector(".transport-loudness-pill", timeout=4000)
            title = zh.locator(".transport-loudness-pill").get_attribute("title") or ""
            assert "实时主控响度监视器" in title
            open_mixer_loudness(zh)
            assert "重置" in (zh.locator(".loudness-head").inner_text() or "")
            for width in (1366, 1280):
                zh.set_viewport_size({"width": width, "height": 760})
                zh.wait_for_timeout(120)
                assert zh.locator(".transport-loudness-pill").is_visible(), width
                layout = zh.evaluate("""() => {
                  const pill = document.querySelector('.transport-loudness-pill')
                  const center = document.querySelector('.transport-center')
                  return {
                    pillRight: pill.getBoundingClientRect().right,
                    centerLeft: center.getBoundingClientRect().left,
                    overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
                  }
                }""")
                assert layout["pillRight"] < layout["centerLeft"], (width, layout)
                assert layout["overflow"] == 0, (width, layout)
            for width in (1200, 1100):
                zh.set_viewport_size({"width": width, "height": 760})
                zh.wait_for_timeout(150)
                assert zh.locator(".transport-loudness-pill").count() == 0 or not zh.locator(".transport-loudness-pill").is_visible(), width
                overflow = zh.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth")
                assert overflow == 0, (width, overflow)

            without_channel.close()
            popup.close()
            zh.close()
            context.close()
            browser.close()

            serious = [item for item in errors if "favicon" not in item.lower()]
            assert not serious, "\n".join(serious)
    finally:
        server.terminate()
        try:
            server.wait(timeout=5)
        except subprocess.TimeoutExpired:
            server.kill()
