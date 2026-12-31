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
ARTIFACTS = ROOT / "artifacts" / "e2e_screenshots" / "m51_plugin_host"


def wait_health(base: str):
    deadline = time.time() + 12
    while time.time() < deadline:
        try:
            if httpx.get(f"{base}/api/health", timeout=0.5, headers=loopback_auth_headers()).status_code == 200:
                return
        except Exception:
            time.sleep(0.1)
    raise RuntimeError("server did not start")


def wait_for(predicate, timeout=10.0, interval=0.12, message="condition timed out"):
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


def wait_project_state(base: str, project_id: str, predicate, timeout=8.0):
    return wait_for(
        lambda: (lambda payload: payload if predicate(payload) else None)(httpx.get(f"{base}/api/projects/{project_id}", timeout=1.0, headers=loopback_auth_headers()).json()),
        timeout=timeout,
        message="project state condition was not met",
    )


def start_server(tmp_path: Path, *, fixture: bool) -> tuple[subprocess.Popen, str]:
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(tmp_path / "data")
    if fixture:
        env["BDF_STUDIO_CI_PLUGIN_FIXTURE"] = "1"
    else:
        env.pop("BDF_STUDIO_CI_PLUGIN_FIXTURE", None)
        env.pop("BDF_STUDIO_PLUGIN_PATHS", None)
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    env["BDF_STUDIO_PORT"] = str(port)
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    stdout = open(ARTIFACTS / f"server-{port}.stdout.log", "w")
    stderr = open(ARTIFACTS / f"server-{port}.stderr.log", "w")
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=stdout, stderr=stderr)
    return server, f"http://127.0.0.1:{port}"


def open_mixer(page):
    if page.locator(".mixer-panel").count() == 0:
        page.locator(".mixer-toggle").click()
        page.wait_for_selector(".mixer-panel", timeout=5000)


def close_fx_drawer_if_open(page):
    if page.locator(".mixer-fx-drawer").count():
        page.get_by_label("Close FX panel").click()
        page.wait_for_selector(".mixer-fx-drawer", state="detached", timeout=4000)


def open_master_fx(page):
    open_mixer(page)
    head_text = page.locator(".mixer-fx-head").inner_text() if page.locator(".mixer-fx-head").count() else ""
    if page.locator(".mixer-fx-drawer").count() and "Master" not in head_text:
        close_fx_drawer_if_open(page)
    if page.locator(".mixer-fx-drawer").count() == 0:
        page.locator(".mixer-master-strip").locator("button", has_text="FX").click()
        page.wait_for_selector(".mixer-fx-drawer", timeout=5000)


def open_plugin_browser(page):
    page.get_by_label("Open FX library").click()
    page.wait_for_selector(".fx-library-modal", timeout=5000)
    page.locator(".fx-library-tabs button", has_text="Native Plugins").click()
    page.wait_for_selector(".plugin-browser", timeout=5000)


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_m51_missing_optional_host_browser_guidance(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")
    server, base = start_server(tmp_path, fixture=False)
    try:
        wait_health(base)
        capabilities = httpx.get(f"{base}/api/plugins/capabilities", timeout=2, headers=loopback_auth_headers()).json()
        if capabilities["available"]:
            pytest.skip("pedalboard is installed in this environment, so the missing-host browser slice is not applicable")
        httpx.post(f"{base}/api/projects", json={"title": "M5.1 Missing Host QA"}, headers=loopback_auth_headers()).json()
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            try:
                page = browser.new_page(viewport={"width": 1240, "height": 840}, locale="en-US")
                page.goto(f"{base}/?m51-missing={time.time()}", wait_until="networkidle")
                page.wait_for_selector(".track-card, .mixer-toggle", timeout=5000)
                open_master_fx(page)
                open_plugin_browser(page)
                wait_for(lambda: "Native plugin host unavailable" in page.locator(".plugin-browser-status").inner_text(), timeout=6, message="missing-host guidance never rendered")
                assert 'pip install -e &quot;.[plugins]&quot;' not in page.content()
                assert 'pip install -e ".[plugins]"' in page.locator(".plugin-browser-status").inner_text()
                assert not page.locator("button", has_text="Scan default folders").first.is_enabled()
                assert not page.locator("button", has_text="Scan folder").first.is_enabled()
                page.screenshot(path=str(ARTIFACTS / "m51-missing-host.png"), full_page=True)
            finally:
                browser.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=5)
        except subprocess.TimeoutExpired:
            server.kill()


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_m51_fixture_plugin_scan_mount_parameters_undo_and_persistence(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    scan_dir = tmp_path / "fixture-plugins"
    (scan_dir / "BDF Studio Test Gain.vst3").mkdir(parents=True)
    (scan_dir / "BDF Studio Test Instrument.vst3").mkdir()
    (scan_dir / "Broken.vst3").mkdir()
    server, base = start_server(tmp_path, fixture=True)
    try:
        wait_health(base)
        capabilities = httpx.get(f"{base}/api/plugins/capabilities", timeout=2, headers=loopback_auth_headers()).json()
        assert capabilities["available"] is True and capabilities["fixture"] is True
        project = httpx.post(f"{base}/api/projects", json={"title": "M5.1 Plugin Browser QA"}, headers=loopback_auth_headers()).json()
        project_id = project["id"]
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            try:
                page = browser.new_page(viewport={"width": 1100, "height": 780}, locale="en-US")
                console_errors = []
                failed_responses = []
                page.on("console", lambda message: console_errors.append(message.text) if message.type == "error" else None)
                page.on("response", lambda response: failed_responses.append(f"{response.status} {response.url}") if response.status >= 400 else None)
                page.goto(f"{base}/?m51={time.time()}", wait_until="networkidle")
                page.wait_for_selector(".track-card, .mixer-toggle", timeout=5000)
                open_master_fx(page)
                open_plugin_browser(page)
                assert "bypassed live" in page.locator(".plugin-browser-status").inner_text()
                assert "CI fixture host" in page.locator(".plugin-browser-status").inner_text()
                page.get_by_label("Plugin folder path").fill(str(scan_dir))
                page.locator("button", has_text="Scan folder").click()
                page.wait_for_selector(".plugin-card[data-plugin-path]", timeout=12000)
                assert page.locator(".plugin-card[data-plugin-path]").count() == 2
                assert page.locator(".plugin-insert").count() == 1
                assert page.locator(".plugin-unavailable", has_text="Instrument").count() == 1
                assert "Some plugins could not be inspected" in page.locator(".plugin-scan-errors").inner_text()
                overflow = page.locator(".fx-library-results").evaluate("el => el.scrollWidth - el.clientWidth")
                assert overflow <= 2

                page.locator(".plugin-insert").click()
                page.wait_for_selector(".fx-library-modal", state="detached", timeout=12000)
                page.wait_for_selector(".external-plugin-band", timeout=6000)
                assert "BDF Studio Test Gain" in page.locator(".mixer-fx-drawer").inner_text()
                assert "Offline render only" in page.locator(".external-plugin-realtime-note").inner_text()
                saved = wait_project_state(
                    base,
                    project_id,
                    lambda payload: payload if payload.get("master_effects") and payload["master_effects"][0].get("type") == "external_plugin" else None,
                )
                effect = saved["master_effects"][0]
                assert effect["external_plugin"]["path"] == str((scan_dir / "BDF Studio Test Gain.vst3").resolve())
                assert effect["external_plugin"]["parameters"]["gain"] == pytest.approx(0.5)

                undo = page.locator("button[aria-label='Undo']").first
                redo = page.locator("button[aria-label='Redo']").first
                wait_for(lambda: undo.is_enabled(), message="undo button never became enabled")
                undo.click()
                wait_project_state(base, project_id, lambda payload: payload if not payload.get("master_effects") else None)
                wait_for(lambda: redo.is_enabled(), message="redo button never became enabled")
                redo.click()
                wait_project_state(base, project_id, lambda payload: payload if payload.get("master_effects") and payload["master_effects"][0].get("type") == "external_plugin" else None)
                page.wait_for_selector(".external-plugin-band", timeout=5000)

                gain_input = page.locator("input[aria-label='Gain value']")
                gain_input.fill("1.25")
                gain_input.press("Enter")  # DraftNumberInput commits on Enter/blur
                wait_project_state(
                    base,
                    project_id,
                    lambda payload: payload if payload.get("master_effects") and abs(payload["master_effects"][0]["external_plugin"]["parameters"].get("gain", 0) - 1.25) < 1e-6 else None,
                    timeout=9,
                )
                assert page.locator(".external-plugin-param[data-plugin-parameter='gain'] input[aria-label='Gain value']").input_value() == "1.25"

                undo.click()
                wait_project_state(
                    base,
                    project_id,
                    lambda payload: payload if payload.get("master_effects") and abs(payload["master_effects"][0]["external_plugin"]["parameters"].get("gain", 0) - 0.5) < 1e-6 else None,
                    timeout=9,
                )
                redo.click()
                wait_project_state(
                    base,
                    project_id,
                    lambda payload: payload if payload.get("master_effects") and abs(payload["master_effects"][0]["external_plugin"]["parameters"].get("gain", 0) - 1.25) < 1e-6 else None,
                    timeout=9,
                )

                page.reload(wait_until="networkidle")
                page.wait_for_selector(".track-card, .mixer-toggle", timeout=5000)
                open_master_fx(page)
                page.wait_for_selector(".external-plugin-band", timeout=5000)
                persisted = httpx.get(f"{base}/api/projects/{project_id}", timeout=2, headers=loopback_auth_headers()).json()["master_effects"][0]
                assert persisted["type"] == "external_plugin"
                assert persisted["external_plugin"]["parameters"]["gain"] == pytest.approx(1.25)
                assert persisted["external_plugin"]["parameter_metadata"][0]["name"] == "gain"
                assert "BDF Studio Test Gain" in page.locator(".mixer-fx-drawer").inner_text()
                page.screenshot(path=str(ARTIFACTS / "m51-plugin-browser.png"), full_page=True)

                page.locator(".lang-toggle").click()
                page.wait_for_function("document.documentElement.lang === 'zh-CN'", timeout=5000)
                assert "仅离线渲染：冻结与导出时生效。" in page.locator(".external-plugin-realtime-note").inner_text()
                page.locator(".insert-library").click()
                page.wait_for_selector(".fx-library-modal", timeout=5000)
                page.locator(".fx-library-tabs button", has_text="原生插件").click()
                page.wait_for_selector(".plugin-browser", timeout=5000)
                assert "扫描默认目录" in page.locator(".plugin-browser").inner_text()
                assert "扫描目录以发现 VST3/AU 插件" in page.locator(".plugin-browser").inner_text()
                zh_overflow = page.locator(".fx-library-results").evaluate("el => el.scrollWidth - el.clientWidth")
                assert zh_overflow <= 2
                page.screenshot(path=str(ARTIFACTS / "m51-plugin-browser-zh.png"), full_page=True)

                unexpected_console = [item for item in console_errors if "favicon" not in item.lower()]
                unexpected_responses = [item for item in failed_responses if "favicon" not in item.lower()]
                assert unexpected_console == []
                assert unexpected_responses == []
            finally:
                browser.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=5)
        except subprocess.TimeoutExpired:
            server.kill()
