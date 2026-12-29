import os
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from tests.browser_utils import default_browser_executable, loopback_auth_headers, open_studio_tab

ROOT = Path(__file__).resolve().parent.parent
ARTIFACTS = ROOT / "artifacts" / "e2e_screenshots" / "render_progress_shortcuts_qa"


def wait_health(base: str, timeout: float = 10.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            if httpx.get(f"{base}/api/health", timeout=0.5, headers=loopback_auth_headers()).status_code == 200:
                return
        except Exception:
            time.sleep(0.1)
    raise RuntimeError("test server did not become healthy")


def wait_job(base: str, job_id: str, timeout: float = 12.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        job = httpx.get(f"{base}/api/jobs/{job_id}", timeout=3.0, headers=loopback_auth_headers()).json()
        if job["status"] in {"completed", "failed", "canceled"}:
            return job
        time.sleep(0.1)
    raise AssertionError("render job did not finish")


def custom_badge_count(row):
    return row.locator(".shortcut-bindings em").filter(has_text="Custom").count()


def waveform_stats_script():
    return """region => {
      const canvas = document.querySelector('.arrangement-view canvas')
      const ctx = canvas.getContext('2d')
      const scale = canvas.width / canvas.getBoundingClientRect().width
      const x0 = Math.max(0, Math.round((region.x + 6) * scale))
      const x1 = Math.min(canvas.width, Math.round((region.x + region.w - 6) * scale))
      const y0 = Math.max(0, Math.round((region.y + 21) * scale))
      const y1 = Math.min(canvas.height, Math.round((region.y + region.h - 4) * scale))
      const data = ctx.getImageData(x0, y0, Math.max(1, x1 - x0), Math.max(1, y1 - y0)).data
      const width = Math.max(1, x1 - x0)
      const height = Math.max(1, y1 - y0)
      let dark = 0
      let columnsWithFivePlus = 0
      for (let x = 0; x < width; x++) {
        let columnDark = 0
        for (let y = 0; y < height; y++) {
          const index = (y * width + x) * 4
          if (data[index] + data[index + 1] + data[index + 2] < 190) {
            dark++
            columnDark++
          }
        }
        if (columnDark >= 5) columnsWithFivePlus++
      }
      return { dark, columnsWithFivePlus, width, height }
    }"""


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_clip_render_progress_waveform_and_shortcut_center_browser_slice(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(tmp_path / "data")
    env["BDF_STUDIO_PORT"] = "8897"
    env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
    env["BDF_STUDIO_CI_FIXTURE_DELAY_SECONDS"] = "1.0"
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = "http://127.0.0.1:8897"
    try:
        wait_health(base)
        project = httpx.post(f"{base}/api/projects", json={"title": "Render Progress Shortcut QA"}, headers=loopback_auth_headers()).json()
        track = project["tracks"][0]
        for payload in [
            {"start_ticks": 0, "duration_ticks": 480, "pitch": 60, "lyric": "你", "velocity": 90},
            {"start_ticks": 2880, "duration_ticks": 480, "pitch": 67, "lyric": "好", "velocity": 90},
        ]:
            response = httpx.post(f"{base}/api/projects/{project['id']}/tracks/{track['id']}/notes", json=payload, headers=loopback_auth_headers())
            assert response.status_code == 200, response.text
        state = httpx.get(f"{base}/api/projects/{project['id']}", headers=loopback_auth_headers()).json()
        clips = sorted(state["tracks"][0]["vocal_clips"], key=lambda clip: clip["start_ticks"])
        assert len(clips) == 2
        ppq = state["ppq"]
        expected_regions = [
            {
                "x": (clip["start_ticks"] / ppq) * 112,
                "y": 27.0,
                "w": max(10.0, (clip["duration_ticks"] / ppq) * 112),
                "h": 56.0,
            }
            for clip in clips
        ]

        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            page = browser.new_page(viewport={"width": 1400, "height": 900})
            errors = []
            failed_requests = []
            page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
            page.on("requestfailed", lambda request: failed_requests.append(request.url) if "ERR_ABORTED" not in str(request.failure or "").upper() and "/api/events" not in request.url else None)
            page.goto(base + "/?task324=render-progress-shortcuts", wait_until="networkidle")
            page.wait_for_selector(".arrangement-view canvas", timeout=5000)
            page.wait_for_timeout(350)
            baseline_stats = page.evaluate(waveform_stats_script(), expected_regions[0])

            open_studio_tab(page, "voice")
            page.wait_for_selector(".render-button", timeout=5000)
            page.locator(".render-button").click()
            page.wait_for_function(
                "expected => document.querySelectorAll('[data-testid=\"vocal-render-progress\"]').length === expected",
                arg=2,
                timeout=4000,
            )
            pill = page.locator('[data-testid="piano-vocal-render-progress"]')
            assert pill.is_visible()
            page.wait_for_function(
                """() => [...document.querySelectorAll('[data-testid="vocal-render-progress"] .vocal-render-progress-fill')]
                  .some(fill => parseFloat(fill.style.width) > 0)""",
                timeout=4000,
            )
            geometry = page.evaluate(
                """() => [...document.querySelectorAll('[data-testid="vocal-render-progress"]')].map(el => ({
                  x: parseFloat(el.style.left), y: parseFloat(el.style.top), w: parseFloat(el.style.width), h: parseFloat(el.style.height),
                  text: el.textContent, fill: parseFloat(el.querySelector('.vocal-render-progress-fill').style.width)
                }))"""
            )
            assert len(geometry) == 2
            for actual, expected in zip(geometry, expected_regions, strict=True):
                assert actual["x"] == pytest.approx(expected["x"], abs=1.0)
                assert actual["y"] == pytest.approx(expected["y"], abs=1.0)
                assert actual["w"] == pytest.approx(expected["w"], abs=1.0)
                assert actual["h"] == pytest.approx(expected["h"], abs=1.0)
                assert "%" in actual["text"] or "queu" in actual["text"].lower() or "排队" in actual["text"]
            assert max(item["fill"] for item in geometry) > 0
            assert pill.inner_text().strip()
            pill_box = pill.bounding_box()
            toolbar_box = page.locator('.piano-roll-shell .editor-toolbar').first.bounding_box()
            assert pill_box and toolbar_box, "Piano render progress pill must have visible geometry"
            assert pill_box["width"] > 20 and pill_box["height"] > 10
            assert pill_box["x"] >= toolbar_box["x"] - 1 and pill_box["x"] + pill_box["width"] <= toolbar_box["x"] + toolbar_box["width"] + 1, f"pill clipped horizontally: pill={pill_box} toolbar={toolbar_box}"
            assert pill_box["y"] >= toolbar_box["y"] - 1 and pill_box["y"] + pill_box["height"] <= toolbar_box["y"] + toolbar_box["height"] + 1, f"pill clipped vertically: pill={pill_box} toolbar={toolbar_box}"
            pill_hit_visible = pill.evaluate("""el => {
              const rect = el.getBoundingClientRect()
              const hit = document.elementFromPoint(rect.left + rect.width / 2, rect.top + rect.height / 2)
              return hit === el || el.contains(hit)
            }""")
            assert pill_hit_visible, f"Piano render progress pill is covered by another surface: pill={pill_box} toolbar={toolbar_box}"
            ARTIFACTS.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(ARTIFACTS / "01_clip_progress_running.png"), full_page=True)

            jobs = httpx.get(f"{base}/api/jobs", headers=loopback_auth_headers()).json()
            vocal_jobs = [job for job in jobs if job["mode"] == "svs_score"]
            assert vocal_jobs
            final_job = wait_job(base, vocal_jobs[0]["id"])
            assert final_job["status"] == "completed", final_job
            assert set(final_job.get("clip_progress") or {}) == {clip["id"] for clip in clips}
            assert all(value == pytest.approx(1.0) for value in final_job["clip_progress"].values())
            page.wait_for_function(
                "document.querySelectorAll('[data-testid=\"vocal-render-progress\"]').length === 0",
                timeout=6000,
            )
            page.wait_for_timeout(250)
            rendered_stats = page.evaluate(waveform_stats_script(), expected_regions[0])
            assert rendered_stats["columnsWithFivePlus"] > baseline_stats["columnsWithFivePlus"] + 4, (baseline_stats, rendered_stats)
            page.screenshot(path=str(ARTIFACTS / "02_rendered_waveform.png"), full_page=True)

            # Conflict detection is explicit and does not allow two same-scope/global actions on one chord.
            page.locator('[data-testid="shortcut-help-button"]').click()
            page.wait_for_selector(".shortcut-help-modal", timeout=4000)
            assert page.locator(".shortcut-row").count() >= 25
            copy_row = page.locator('[data-action-id="arrangement.copy"]')
            copy_row.get_by_role("button", name="Customize", exact=True).click()
            page.keyboard.press("Control+z")
            assert page.locator(".shortcut-conflict").is_visible()
            assert copy_row.get_by_role("button", name="Apply", exact=True).is_disabled()
            copy_row.get_by_role("button", name="Cancel", exact=True).click()

            # Search/filter, capture, persistence, behavior resolution, per-action reset, and printable ? opening.
            page.locator('[data-testid="shortcut-search"]').fill("quantize")
            assert page.locator('[data-action-id="piano.quantize"]').is_visible()
            assert page.locator('[data-action-id="transport.play-pause"]').count() == 0
            page.locator('[data-testid="shortcut-search"]').fill("")
            assert page.locator('[data-action-id="transport.play-pause"]').is_visible()
            category_tabs = page.locator(".shortcut-category-tabs")
            transport_tab = category_tabs.get_by_role("tab", name="Transport", exact=True)
            transport_tab.click()
            assert transport_tab.get_attribute("aria-selected") == "true"
            assert page.locator('[data-action-id="transport.play-pause"]').is_visible()
            assert page.locator('[data-action-id="arrangement.copy"]').count() == 0
            assert page.locator('[data-action-id="mixer.toggle"]').count() == 0
            all_tab = category_tabs.get_by_role("tab", name="All shortcuts", exact=True)
            all_tab.click()
            assert all_tab.get_attribute("aria-selected") == "true"
            assert page.locator('[data-action-id="arrangement.copy"]').is_visible()
            loop_row = page.locator('[data-action-id="transport.toggle-loop"]')
            loop_row.get_by_role("button", name="Customize", exact=True).click()
            page.keyboard.press("Control+Alt+l")
            assert "Ctrl+Alt+L" in loop_row.inner_text()
            loop_row.get_by_role("button", name="Apply", exact=True).click()
            assert custom_badge_count(loop_row) == 1
            assert "Ctrl+Alt+L" in loop_row.inner_text()
            mixer_row = page.locator('[data-action-id="mixer.toggle"]')
            mixer_row.get_by_role("button", name="Customize", exact=True).click()
            page.keyboard.press("Control+Alt+m")
            mixer_row.get_by_role("button", name="Apply", exact=True).click()
            assert custom_badge_count(mixer_row) == 1
            assert "Ctrl/⌘+Alt+L" in (page.locator(".loop-toggle").get_attribute("title") or "")
            assert "Ctrl/⌘+Alt+M" in (page.locator(".mixer-toggle").first.get_attribute("title") or "")
            page.locator('[data-testid="shortcut-search"]').fill("ctrl+alt+l")
            assert page.locator('[data-action-id="transport.toggle-loop"]').is_visible()
            assert page.locator('[data-action-id="transport.play-pause"]').count() == 0
            page.locator('[data-testid="shortcut-search"]').fill("")
            page.keyboard.press("Escape")
            page.wait_for_selector(".shortcut-help-modal", state="detached", timeout=4000)

            assert "active" not in (page.locator(".loop-toggle").get_attribute("class") or "")
            page.keyboard.press("Control+Alt+l")
            page.wait_for_function("document.querySelector('.loop-toggle')?.classList.contains('active')", timeout=2000)
            page.keyboard.press("l")
            page.wait_for_timeout(250)
            assert page.locator(".loop-toggle").evaluate("el => el.classList.contains('active')") is True
            page.keyboard.press("Control+Alt+l")
            page.wait_for_function("!document.querySelector('.loop-toggle')?.classList.contains('active')", timeout=2000)

            page.reload(wait_until="networkidle")
            page.keyboard.press("Shift+Slash")
            page.wait_for_selector(".shortcut-help-modal", timeout=4000)
            loop_row = page.locator('[data-action-id="transport.toggle-loop"]')
            assert "Ctrl+Alt+L" in loop_row.inner_text()
            assert custom_badge_count(loop_row) == 1
            mixer_row = page.locator('[data-action-id="mixer.toggle"]')
            assert "Ctrl+Alt+M" in mixer_row.inner_text()
            assert custom_badge_count(mixer_row) == 1
            loop_row.get_by_role("button", name="Reset", exact=True).click()
            assert "Ctrl+Alt+L" not in loop_row.inner_text()
            assert "L" in loop_row.inner_text()
            page.keyboard.press("Escape")
            page.wait_for_selector(".shortcut-help-modal", state="detached", timeout=4000)
            loop_was_active = page.locator(".loop-toggle").evaluate("el => el.classList.contains('active')")
            page.keyboard.press("l")
            page.wait_for_function(
                "wasActive => document.querySelector('.loop-toggle')?.classList.contains('active') !== wasActive",
                arg=loop_was_active,
                timeout=2000,
            )
            assert (page.locator(".loop-toggle").get_attribute("title") or "").endswith("— L")
            page.screenshot(path=str(ARTIFACTS / "03_shortcut_center_reset.png"), full_page=True)

            # Reset-all clears remaining overrides; Chinese labels and the narrow single-column layout remain usable.
            page.keyboard.press("Shift+Slash")
            page.wait_for_selector(".shortcut-help-modal", timeout=4000)
            mixer_row = page.locator('[data-action-id="mixer.toggle"]')
            assert custom_badge_count(mixer_row) == 1
            page.locator(".shortcut-reset-all").click()
            page.locator('[data-testid="daw-dialog-confirm"]').click()
            assert custom_badge_count(mixer_row) == 0
            assert page.evaluate("window.localStorage.getItem('bdf_studio_shortcut_overrides_v1')") is None
            page.keyboard.press("Escape")
            page.wait_for_selector(".shortcut-help-modal", state="detached", timeout=4000)

            page.locator(".lang-toggle").click()
            page.wait_for_function("document.documentElement.lang === 'zh-CN'", timeout=2000)
            page.locator('[data-testid="shortcut-help-button"]').click()
            page.wait_for_selector(".shortcut-help-modal", timeout=4000)
            zh_text = page.locator(".shortcut-help-modal").inner_text()
            for text in ["快捷键", "全部快捷键", "编曲", "钢琴卷帘", "混音台", "走带控制", "切换循环播放", "自定义", "全部恢复默认"]:
                assert text in zh_text
            page.set_viewport_size({"width": 680, "height": 850})
            page.wait_for_timeout(180)
            narrow_layout = page.evaluate("""() => {
              const modal = document.querySelector('.shortcut-help-modal')
              const rows = [...document.querySelectorAll('.shortcut-row')]
              return {
                width: modal.getBoundingClientRect().width,
                viewport: window.innerWidth,
                modalOverflow: modal.scrollWidth > modal.clientWidth + 1,
                rowOverflow: rows.some(row => row.scrollWidth > row.clientWidth + 1),
              }
            }""")
            assert narrow_layout["width"] <= narrow_layout["viewport"] - 20
            assert narrow_layout["modalOverflow"] is False
            assert narrow_layout["rowOverflow"] is False
            page.screenshot(path=str(ARTIFACTS / "04_shortcut_center_zh_narrow.png"), full_page=True)

            assert errors == []
            assert failed_requests == []
            browser.close()
    finally:
        server.terminate()
        server.wait(timeout=5)
