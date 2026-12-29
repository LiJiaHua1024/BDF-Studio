"""Phase 4B: Real Chromium Playwright E2E tests for ShortcutHelp, Focus/Input Guard,
First-Run Welcome Onboarding, and .bdf-template.zip Export/Import.

Replaces static-regex coverage for Top 5 (Shortcut Center, conflict detection, Escape-in-recording,
input focus guard) and Top 10 (First-run welcome wizard, dismiss persistence, template zip download/upload).
"""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
import zipfile
from pathlib import Path

import httpx
import pytest

from tests.browser_utils import default_browser_executable

_HTTP = httpx.Client(trust_env=False, timeout=20.0)


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _wait_health(base: str, timeout: float = 30.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            r = _HTTP.get(f"{base}/api/health", timeout=2.0)
            if r.status_code == 200:
                return
        except Exception:
            pass
        time.sleep(0.25)
    raise RuntimeError(f"server did not become healthy at {base}")


@pytest.fixture(scope="module")
def studio_server(tmp_path_factory: pytest.TempPathFactory):
    root = Path(__file__).resolve().parents[1]
    port = _free_port()
    base = f"{'http'}://127.0.0.1:{port}"
    data_dir = tmp_path_factory.mktemp("phase4b_e2e_data")
    full_env = {
        **os.environ,
        "BDF_STUDIO_DATA_DIR": str(data_dir),
        "BDF_STUDIO_HOST": "127.0.0.1",
        "BDF_STUDIO_PORT": str(port),
        "BDF_STUDIO_NO_BROWSER": "1",
        "BDF_STUDIO_DISABLE_LOCAL_CATALOG": "1",
        "BDF_STUDIO_CI_SYNTH_FIXTURE": "1",
        "PYTHONIOENCODING": "utf-8",
    }
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "bdf_studio.server.app:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--log-level",
            "warning",
        ],
        cwd=str(root),
        env=full_env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        _wait_health(base)
        yield base
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=8)
        except subprocess.TimeoutExpired:
            proc.kill()


def test_shortcut_help_real_browser_recording_conflict_escape_and_input_guard(studio_server: str):
    """ShortcutHelp: open modal, input guard, conflict detection, Escape cancels recording only."""
    playwright = pytest.importorskip("playwright.sync_api")
    base = studio_server

    project = _HTTP.post(f"{base}/api/projects", json={"title": "Phase4B Shortcuts E2E"}).json()
    pid = project["id"]

    with playwright.sync_playwright() as p:
        browser = p.chromium.launch(
            executable_path=default_browser_executable(),
            headless=True,
            args=["--mute-audio"],
        )
        context = browser.new_context(viewport={"width": 1440, "height": 900})
        page = context.new_page()
        page.add_init_script(
            """
            window.localStorage.setItem('bdf_studio_ui_locale', 'en');
            window.localStorage.setItem('bdf_studio_first_run_template_welcome_dismissed', '1');
            """
        )
        page.goto(f"{base}/?project={pid}", wait_until="domcontentloaded")
        page.locator(".transport-bar").wait_for(state="visible", timeout=20000)

        # Open ShortcutHelp modal via transport bar button
        page.locator('[data-testid="shortcut-help-button"]').click()
        modal = page.locator(".shortcut-help-modal")
        modal.wait_for(state="visible", timeout=5000)

        # Typing in search input must filter rows without triggering global shortcuts
        search_input = modal.locator('[data-testid="shortcut-search"]')
        search_input.wait_for(state="visible", timeout=5000)
        search_input.fill("play")
        page.wait_for_timeout(150)
        assert modal.locator(".shortcut-row").count() >= 1

        # Clear search and start recording on a customizable shortcut that is NOT Undo
        search_input.fill("")
        page.wait_for_timeout(150)
        candidate_row = modal.locator(
            '.shortcut-row:not([data-action-id="global.undo"])'
        ).filter(has=page.locator("button.shortcut-customize:not([disabled])")).first
        action_id = candidate_row.get_attribute("data-action-id")
        assert action_id
        target_row = modal.locator(f'.shortcut-row[data-action-id="{action_id}"]')
        target_row.locator("button.shortcut-customize").click()

        capture = target_row.locator(".shortcut-capture")
        capture.wait_for(state="visible", timeout=5000)
        capture.focus()

        # Press Ctrl+Z -> conflicts with Undo -> conflict alert visible & Apply disabled
        page.keyboard.press("Control+z")
        conflict_alert = target_row.locator('.shortcut-conflict[role="alert"]')
        conflict_alert.wait_for(state="visible", timeout=5000)
        apply_btn = capture.get_by_role("button", name="Apply")
        assert apply_btn.is_disabled(), "Apply must stay disabled on shortcut conflict"

        # Press Escape while recording -> must cancel recording WITHOUT closing ShortcutHelp modal
        page.keyboard.press("Escape")
        capture.wait_for(state="hidden", timeout=5000)
        assert modal.is_visible(), "Escape during shortcut recording must not close modal"

        # Press Escape again (no longer recording) -> modal must close
        page.keyboard.press("Escape")
        modal.wait_for(state="hidden", timeout=5000)

        browser.close()


def test_first_run_welcome_and_template_package_zip_real_browser_e2e(
    tmp_path: Path,
):
    """Fresh workspace shows FirstRunWelcomeCard, dismiss persists on reload, and template .zip export/import works."""
    playwright = pytest.importorskip("playwright.sync_api")
    root = Path(__file__).resolve().parents[1]
    port = _free_port()
    base = f"{'http'}://127.0.0.1:{port}"
    data_dir = tmp_path / "fresh_onboarding_data"
    data_dir.mkdir(parents=True, exist_ok=True)
    full_env = {
        **os.environ,
        "BDF_STUDIO_DATA_DIR": str(data_dir),
        "BDF_STUDIO_HOST": "127.0.0.1",
        "BDF_STUDIO_PORT": str(port),
        "BDF_STUDIO_NO_BROWSER": "1",
        "BDF_STUDIO_DISABLE_LOCAL_CATALOG": "1",
        "BDF_STUDIO_CI_SYNTH_FIXTURE": "1",
        "PYTHONIOENCODING": "utf-8",
    }
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "bdf_studio.server.app:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--log-level",
            "warning",
        ],
        cwd=str(root),
        env=full_env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        _wait_health(base)
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(
                executable_path=default_browser_executable(),
                headless=True,
                args=["--mute-audio"],
            )
            context = browser.new_context(
                viewport={"width": 1440, "height": 900},
                accept_downloads=True,
            )
            page = context.new_page()
            # Only set locale; leave welcome dismissed key unset
            page.add_init_script("window.localStorage.setItem('bdf_studio_ui_locale', 'en');")
            page.goto(base, wait_until="domcontentloaded")
            page.locator(".transport-bar").wait_for(state="visible", timeout=20000)

            # 1. First-run welcome card must be visible on a fresh blank workspace
            welcome = page.locator(".first-run-welcome")
            welcome.wait_for(state="visible", timeout=10000)
            assert welcome.locator(".first-run-template-card").count() >= 1

            # 2. Dismiss welcome card and verify reload keeps it dismissed
            welcome.locator(".first-run-welcome-close").click()
            welcome.wait_for(state="hidden", timeout=5000)
            page.reload(wait_until="domcontentloaded")
            page.locator(".transport-bar").wait_for(state="visible", timeout=20000)
            page.wait_for_timeout(450)
            assert not welcome.is_visible(), "Dismissed welcome card must stay hidden after reload"

            # 3. Open Project Manager, save local template, export real .bdf-template.zip
            page.locator('button.project-action').click()
            popover = page.locator(".project-manager-popover")
            popover.wait_for(state="visible", timeout=5000)
            # Templates sit behind their own tab in the project manager.
            popover.locator(".project-manager-tab", has_text="Templates").click()

            popover.locator(".template-name-input").fill("Phase4B Starter")
            popover.locator(".template-save-button").click()
            row = popover.locator(".template-library-row").first
            row.wait_for(state="visible", timeout=8000)

            # Click Export on the template row; verify real browser download & valid ZIP
            export_responses: list[tuple[int, str]] = []
            page.on(
                "response",
                lambda resp: export_responses.append((resp.status, resp.url))
                if "/templates/" in resp.url
                else None,
            )

            try:
                with page.expect_download(timeout=10000) as dl_info:
                    row.locator(".template-export-button").click()
                download = dl_info.value
                exported_zip = tmp_path / download.suggested_filename
                download.save_as(str(exported_zip))
            except Exception as exc:
                msg_text = popover.locator(".template-message").inner_text() if popover.locator(".template-message").count() else ""
                raise AssertionError(
                    f"Download failed ({exc}); export_responses={export_responses}; template_message={msg_text!r}"
                ) from exc
            assert exported_zip.name.endswith(".bdf-template.zip")
            with zipfile.ZipFile(exported_zip, "r") as zf:
                assert len(zf.namelist()) >= 1

            # 4. Upload a corrupt .bdf-template.zip -> must show error message
            corrupt_zip = tmp_path / "corrupt.bdf-template.zip"
            corrupt_zip.write_bytes(b"not-a-valid-zip-payload")
            with page.expect_file_chooser(timeout=5000) as fc_info:
                popover.locator(".template-import-button").click()
            fc_info.value.set_files(str(corrupt_zip))
            msg = popover.locator(".template-message")
            msg.wait_for(state="visible", timeout=8000)
            assert len(msg.inner_text().strip()) > 0

            # 5. Upload the valid exported .bdf-template.zip -> count increases from 1 to 2
            with page.expect_file_chooser(timeout=5000) as fc_info2:
                popover.locator(".template-import-button").click()
            fc_info2.value.set_files(str(exported_zip))
            page.wait_for_function(
                "() => document.querySelectorAll('.template-library-row').length >= 2",
                timeout=8000,
            )
            assert popover.locator(".template-library-row").count() >= 2

            browser.close()
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=8)
        except subprocess.TimeoutExpired:
            proc.kill()
