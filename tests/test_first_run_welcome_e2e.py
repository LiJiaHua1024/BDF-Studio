import json
import os
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from tests.browser_utils import default_browser_executable, loopback_auth_headers

ROOT = Path(__file__).resolve().parent.parent
ARTIFACTS = ROOT / "artifacts" / "e2e_screenshots" / "first_run_template_welcome"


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
def test_first_run_template_wizard_browser(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    data = tmp_path / "data"
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(data)
    env["BDF_STUDIO_PORT"] = "8852"
    env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = "http://127.0.0.1:8852"
    results = {"console_errors": []}
    try:
        wait_health(base)
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            page = browser.new_page(viewport={"width": 1400, "height": 900})
            errors = []
            page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
            # Pin the English locale explicitly so the English copy assertions do not depend on the
            # host OS language (a zh-CN desktop otherwise resolves to zh-CN through navigator.languages).
            page.goto(base + "/?qa=first-run-welcome&lang=en", wait_until="networkidle")
            card = page.locator(".first-run-welcome")
            card.wait_for(timeout=8000)
            assert page.locator(".first-run-template-card").count() == 4
            text = card.inner_text()
            primary_buttons = [item.strip() for item in page.locator(".first-run-primary-actions button").all_inner_texts()]
            assert "Open Studio Demo" not in text, "welcome card must not repeat the Open Studio Demo entry"
            assert "Open Studio Demo" not in primary_buttons, primary_buttons
            assert "Start blank project" in text
            assert primary_buttons.count("Start blank project") == 1
            assert page.locator(".first-run-primary-actions button", has_text="Start blank project").first.is_enabled()
            assert all(page.locator(".first-run-template-card").nth(i).is_enabled() for i in range(4))
            assert "Pop Ballad 4/4" in text
            assert "Chinese Pentatonic Arrangement" in text
            assert "Electronic Four-on-the-Floor" in text
            assert "SATB A Cappella" in text
            # Stage 4A dropped the CC0/offline licence footer; the dialog now explains the starting point
            # and is a real modal over a backdrop. Template provenance is still asserted on the created project below.
            assert "Choose a clean starting point to begin arranging." in text
            assert card.get_attribute("aria-modal") == "true"
            assert page.locator(".first-run-welcome-backdrop").count() == 1
            page.screenshot(path=str(ARTIFACTS / "01_first_run_english.png"), full_page=True)

            page.locator(".first-run-welcome-close").click()
            page.wait_for_timeout(250)
            assert card.count() == 0
            page.reload(wait_until="networkidle")
            page.wait_for_timeout(800)
            assert page.locator(".first-run-welcome").count() == 0, "dismissal must be one-time and non-nagging"

            page.evaluate("localStorage.removeItem('bdf_studio_first_run_template_welcome_dismissed')")
            page.reload(wait_until="networkidle")
            page.wait_for_selector(".first-run-welcome", timeout=8000)
            page.get_by_role("button", name="Start blank project").click()
            page.wait_for_timeout(500)
            assert page.locator(".first-run-welcome").count() == 0
            assert page.locator(".title-input").input_value() == "Untitled BDF Studio Project"
            blank_projects = httpx.get(f"{base}/api/projects", timeout=3, headers=loopback_auth_headers()).json()
            assert len(blank_projects) == 1, "blank choice must reuse the auto-created untouched blank project rather than spamming duplicates"
            page.reload(wait_until="networkidle")
            page.wait_for_timeout(700)
            assert page.locator(".first-run-welcome").count() == 0, "completing the blank action must also suppress the card"

            page.evaluate("localStorage.removeItem('bdf_studio_first_run_template_welcome_dismissed')")
            page.goto(base + "/?qa=first-run-welcome-zh&lang=zh-CN", wait_until="networkidle")
            card = page.locator(".first-run-welcome")
            card.wait_for(timeout=8000)
            zh_text = card.inner_text()
            assert "开始你的第一个 BDF Studio 工程" in zh_text
            assert "打开示例工程" not in zh_text, "welcome card must not repeat the Open Studio Demo entry in zh-CN"
            assert [item.strip() for item in page.locator(".first-run-primary-actions button").all_inner_texts()] == ["从空白工程开始"]
            assert "流行抒情 4/4" in zh_text
            assert "国风五声编配" in zh_text
            assert "电子四拍" in zh_text
            assert "四部清唱和声" in zh_text
            page.screenshot(path=str(ARTIFACTS / "02_first_run_chinese.png"), full_page=True)

            page.locator(".first-run-template-card", has_text="流行抒情 4/4").click()
            page.wait_for_timeout(1400)
            assert page.locator(".first-run-welcome").count() == 0
            assert page.locator(".title-input").input_value() == "流行抒情 4/4"
            projects = httpx.get(f"{base}/api/projects", timeout=3, headers=loopback_auth_headers()).json()
            created_summary = next(item for item in projects if item["title"] == "流行抒情 4/4")
            created = httpx.get(f"{base}/api/projects/{created_summary['id']}", timeout=3, headers=loopback_auth_headers()).json()
            assert created["metadata"]["builtin_template_id"] == "pop-ballad-4x4"
            assert created["metadata"]["template_provenance"] == "bdf-builtin-original"
            assert created["metadata"]["community_template"] is False
            assert sum(len(track.get("notes", [])) for track in created["tracks"]) == 18
            assert [track["name"] for track in created["tracks"]] == ["引导人声", "钢琴和声", "低音"]
            assert len(created["chord_track"]["clips"]) == 1
            assert any(item["title"] == "Untitled BDF Studio Project" for item in projects), "the untouched blank project must not be destructively replaced"
            page.screenshot(path=str(ARTIFACTS / "03_builtin_template_project.png"), full_page=True)
            overflow = page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth")
            assert overflow <= 1
            results.update({"created_project_id": created["id"], "project_count": len(projects)})
            browser.close()
        results["console_errors"] = [error for error in errors if "/api/events" not in error and "favicon" not in error]
        assert results["console_errors"] == []
    finally:
        server.terminate()
        try:
            server.wait(timeout=5)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait(timeout=5)
    (ARTIFACTS / "results.json").write_text(json.dumps(results, indent=2))
