import os
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from tests.browser_utils import default_browser_executable, loopback_auth_headers

ROOT = Path(__file__).resolve().parent.parent


def wait_health(base: str):
    deadline = time.time() + 15
    while time.time() < deadline:
        try:
            if httpx.get(f"{base}/api/health", timeout=0.5, headers=loopback_auth_headers()).status_code == 200:
                return
        except Exception:
            time.sleep(0.15)
    raise RuntimeError("server did not start")


def _layout_metrics(page) -> dict:
    return page.evaluate(
        """() => {
          const vw = window.innerWidth;
          const docOverflow = Math.max(0, Math.round(document.documentElement.scrollWidth - vw));
          const topBar = document.querySelector('.transport-bar');
          const topOverflow = topBar ? Math.max(0, Math.round(topBar.scrollWidth - topBar.clientWidth)) : 0;
          const rightOverflow = [];
          for (const el of document.querySelectorAll('.transport-bar button, .transport-bar select, .transport-bar input, .studio-dock button, .studio-drawer-header button, .v2-drawer-tabs button')) {
            const st = window.getComputedStyle(el);
            if (st.display === 'none' || st.visibility === 'hidden') continue;
            const r = el.getBoundingClientRect();
            if (r.width === 0 || r.height === 0) continue;
            if (r.right > vw + 1) rightOverflow.push({ cls: el.className, right: Math.round(r.right), vw });
          }
          return { vw, docOverflow, topOverflow, rightOverflow };
        }"""
    )


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_frontend_en_zh_i18n_switch_persistence_and_layout(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(tmp_path / "data")
    env["BDF_STUDIO_PORT"] = "8822"
    server = subprocess.Popen(
        [sys.executable, "-m", "bdf_studio.server.app"],
        cwd=ROOT,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    base = "http://127.0.0.1:8822"
    try:
        wait_health(base)
        project = httpx.post(f"{base}/api/projects", json={"title": "I18n E2E Project"}, headers=loopback_auth_headers()).json()
        track = project["tracks"][0]
        for note in [
            {"start_ticks": 0, "duration_ticks": 480, "pitch": 60, "lyric": "你"},
            {"start_ticks": 480, "duration_ticks": 480, "pitch": 62, "lyric": "好"},
        ]:
            assert httpx.post(
                f"{base}/api/projects/{project['id']}/tracks/{track['id']}/notes",
                json=note, headers=loopback_auth_headers()
            ).status_code in (200, 201)

        console_errors: list[str] = []
        page_errors: list[str] = []
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(
                headless=True,
                executable_path=str(chrome),
                args=["--no-sandbox", "--disable-dev-shm-usage", "--mute-audio"],
            )
            context = browser.new_context(viewport={"width": 1400, "height": 900})
            page = context.new_page()
            page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
            page.on("pageerror", lambda err: page_errors.append(str(err)))

            # 1. Default boot must be strictly English even if browser navigator language differs.
            page.goto(base, wait_until="networkidle")
            page.wait_for_selector(".lang-toggle", timeout=15000)
            assert page.evaluate("document.documentElement.lang") == "en"
            assert page.locator('.lang-toggle[data-locale="en"]').count() == 1
            assert page.evaluate("localStorage.getItem('bdf_studio_ui_locale')") is None
            assert "Import" in page.locator(".transport-bar").inner_text()
            assert "Export" in page.locator(".transport-bar").inner_text()
            assert "Studio" in page.locator(".transport-bar").inner_text()

            # 2. Switch to Simplified Chinese via TransportBar toggle.
            page.click(".lang-toggle")
            page.wait_for_function("document.documentElement.lang === 'zh-CN'", timeout=5000)
            assert page.evaluate("localStorage.getItem('bdf_studio_ui_locale')") == "zh-CN"
            assert page.locator('.lang-toggle[data-locale="zh-CN"]').count() == 1

            transport_text = page.locator(".transport-bar").inner_text()
            assert "导入" in transport_text
            assert "导出" in transport_text
            assert "工作室" in transport_text
            assert "已保存" in transport_text

            # Check Studio Inspector tabs in zh-CN.
            page.click(".studio-drawer-toggle")
            page.wait_for_selector(".studio-drawer", timeout=5000)
            tabs_text = page.locator(".v2-drawer-tabs").inner_text()
            for expected_tab in ("音色", "歌词", "AI", "资源库", "任务", "导出"):
                assert expected_tab in tabs_text
            page.click(".v2-drawer-tabs button:nth-child(3)")
            assert "AI 音乐工坊" in page.locator(".studio-drawer-body").inner_text()
            assert "上传源音频" in page.locator(".studio-drawer-body").inner_text()  # Stage 4A: "Upload source" button
            page.click(".v2-drawer-tabs button:nth-child(6)")
            assert "导出" in page.locator(".studio-drawer-body").inner_text()
            page.click(".studio-drawer-close")

            # Check Mixer + FX Panel + FX Library + Room Effect in zh-CN.
            page.click(".mixer-toggle")
            page.wait_for_selector(".mixer-panel", timeout=5000)
            assert "混音台" in page.locator(".mixer-panel").inner_text()
            if page.locator(".fx-btn").count() > 0:
                page.locator(".fx-btn").first.click()
                page.wait_for_selector(".v2-fx-panel", timeout=5000)
                fx_text = page.locator(".v2-fx-panel").inner_text()
                assert "效果链" in fx_text
                assert "+ 插入效果器" in fx_text
                if page.locator(".insert-library").count() > 0:
                    page.locator(".insert-library").first.click()
                    page.wait_for_selector(".fx-library-modal", timeout=5000)
                    assert "效果预设库" in page.locator(".fx-library-modal").inner_text()
                    page.keyboard.press("Escape")
                    if page.locator(".fx-library-backdrop").count() > 0:
                        page.locator(".fx-library-backdrop").click(position={"x": 5, "y": 5})
            page.click(".mixer-toggle")

            # Check Automation & Piano Roll Chinese labels at 1400x900 and narrow 1120x800.
            auto_text = page.locator(".automation-panel").inner_text()
            assert "呼吸与音素" in auto_text
            assert "画笔" in auto_text
            metrics_1400 = _layout_metrics(page)
            assert metrics_1400["docOverflow"] == 0, metrics_1400
            assert metrics_1400["topOverflow"] == 0, metrics_1400
            assert metrics_1400["rightOverflow"] == [], metrics_1400

            page.set_viewport_size({"width": 1120, "height": 800})
            page.wait_for_timeout(150)
            metrics_1120 = _layout_metrics(page)
            assert metrics_1120["docOverflow"] == 0, metrics_1120
            assert metrics_1120["topOverflow"] == 0, metrics_1120
            assert metrics_1120["rightOverflow"] == [], metrics_1120

            # 3. Reload persists zh-CN from localStorage.
            page.set_viewport_size({"width": 1400, "height": 900})
            page.reload(wait_until="networkidle")
            page.wait_for_selector(".lang-toggle", timeout=15000)
            assert page.evaluate("document.documentElement.lang") == "zh-CN"
            assert "工作室" in page.locator(".transport-bar").inner_text()

            # 4. Toggle back to English restores 'en' cleanly.
            page.click(".lang-toggle")
            page.wait_for_function("document.documentElement.lang === 'en'", timeout=5000)
            assert page.evaluate("localStorage.getItem('bdf_studio_ui_locale')") == "en"
            en_transport = page.locator(".transport-bar").inner_text()
            assert "Import" in en_transport
            assert "Export" in en_transport
            assert "Studio" in en_transport

            # 5. Query string overrides ?lang=zh and ?lang=en work cleanly.
            page.goto(f"{base}/?lang=zh", wait_until="networkidle")
            page.wait_for_selector(".lang-toggle", timeout=15000)
            assert page.evaluate("document.documentElement.lang") == "zh-CN"
            assert "导入" in page.locator(".transport-bar").inner_text()

            page.goto(f"{base}/?lang=en", wait_until="networkidle")
            page.wait_for_selector(".lang-toggle", timeout=15000)
            assert page.evaluate("document.documentElement.lang") == "en"
            assert "Import" in page.locator(".transport-bar").inner_text()

            assert console_errors == [], console_errors
            assert page_errors == [], page_errors
            browser.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=5)
        except subprocess.TimeoutExpired:
            server.kill()
