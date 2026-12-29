import json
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
ARTIFACTS = ROOT / "artifacts" / "e2e_screenshots" / "project_corruption_recovery"


def unused_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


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
def test_corrupt_project_file_is_visible_but_not_openable(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    data = tmp_path / "data"
    projects = data / "projects"
    projects.mkdir(parents=True)
    corrupt_name = "project_corruptseed.bdfproj"
    (projects / corrupt_name).write_text("{ definitely not valid project json", encoding="utf-8")

    port = unused_port()
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(data)
    env["BDF_STUDIO_PORT"] = str(port)
    env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = f"http://127.0.0.1:{port}"
    results = {"console_errors": []}
    errors = []
    try:
        wait_health(base)
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            page = browser.new_page(viewport={"width": 1400, "height": 900}, locale="en-US")
            page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
            page.goto(base + "/?qa=project-corruption-recovery", wait_until="networkidle")
            page.wait_for_selector(".title-input", timeout=9000)
            assert page.locator(".title-input").input_value() == "Untitled BDF Studio Project"
            assert page.locator(".first-run-welcome").count() == 0, "a workspace with recoverable corrupt project data must not be treated as a first-time empty workspace"

            quick_values = page.locator("select.project-select option").evaluate_all("opts => opts.map(opt => opt.value)")
            assert "project_corruptseed" not in quick_values

            page.locator("button[aria-label='Project manager']").click()
            row = page.locator(".project-manager-row.corrupt")
            row.wait_for(timeout=5000)
            assert corrupt_name in row.inner_text()
            assert "unreadable or invalid" in row.inner_text().lower()
            assert row.locator(".project-open-button").is_disabled()
            assert row.locator("button[title='Pin project']").count() == 0
            # Stage 4A moved duplicate/tag/folder/delete into each row's "More actions" menu.
            row.locator(".project-more-btn").click()
            corrupt_menu = row.locator(".project-row-menu")
            corrupt_menu.wait_for(timeout=3000)
            assert corrupt_menu.get_by_role("menuitem", name="Duplicate project").count() == 0
            assert corrupt_menu.get_by_role("menuitem", name="Edit tags").count() == 0
            assert corrupt_menu.get_by_role("menuitem", name="Delete").count() == 1
            row.locator(".project-more-btn").click()
            corrupt_menu.wait_for(state="detached", timeout=3000)
            page.screenshot(path=str(ARTIFACTS / "01_corrupt_project_visible.png"), full_page=True)
            overflow = page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth")
            assert overflow <= 1

            initial_project_id = page.locator("select.project-select").input_value()
            current_row = page.locator(".project-manager-row.current")
            current_row.locator(".project-more-btn").click()
            current_row.locator(".project-row-menu").get_by_role("menuitem", name="Delete").click()
            page.get_by_test_id("daw-dialog-confirm").click()
            page.wait_for_function(
                "previous => document.querySelector('select.project-select')?.value && document.querySelector('select.project-select').value !== previous",
                arg=initial_project_id,
                timeout=8000,
            )
            assert page.locator(".title-input").input_value() == "Untitled BDF Studio Project"
            assert page.locator(".project-manager-row.corrupt").count() == 1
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
