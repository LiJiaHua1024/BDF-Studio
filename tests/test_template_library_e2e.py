import json
import os
import re
import socket
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlunparse

import httpx
import numpy as np
import pytest
import soundfile as sf

from bdf_studio.core.models import AudioClip, Project, Track, TrackType
from bdf_studio.core.project_store import ProjectStore
from tests.browser_utils import default_browser_executable, loopback_auth_headers

ROOT = Path(__file__).resolve().parent.parent
ARTIFACTS = ROOT / "artifacts" / "e2e_screenshots" / "template_library_qa"


def _unused_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def wait_health(base: str):
    deadline = time.time() + 25
    while time.time() < deadline:
        try:
            if httpx.get(f"{base}/api/health", timeout=0.5, headers=loopback_auth_headers()).status_code == 200:
                return
        except Exception:
            time.sleep(0.1)
    raise RuntimeError("server did not start")


def open_template_library(page):
    """Open the project manager on its Templates tab."""
    page.locator("button.project-action").click()
    page.locator(".project-manager-tab", has_text="Templates").click()


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_local_template_library_browser(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    data = tmp_path / "data"
    (data / "uploads").mkdir(parents=True, exist_ok=True)
    source = data / "uploads" / "browser-template-source.wav"
    sr = 22050
    t = np.arange(sr) / sr
    sf.write(str(source), 0.2 * np.sin(2 * np.pi * 440 * t), sr, subtype="PCM_24")
    project = Project(title="Template Browser Source")
    track = Track(name="Audio", type=TrackType.AUDIO)
    track.clips.append(AudioClip(path=str(source), start_ticks=0, duration_ticks=960))
    project.tracks.append(track)
    store = ProjectStore(data / "projects")
    store.save(project)

    port = _unused_port()
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(data)
    env["BDF_STUDIO_PORT"] = str(port)
    env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = urlunparse(("http", f"127.0.0.1:{port}", "", "", "", ""))
    results = {"console_errors": []}
    try:
        wait_health(base)
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            page = browser.new_page(viewport={"width": 1400, "height": 900}, locale="en-US")
            errors = []
            page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
            page.on("dialog", lambda dialog: dialog.accept())
            page.goto(base + "/?qa=template-library", wait_until="networkidle")
            page.wait_for_timeout(900)
            assert page.locator(".first-run-welcome").count() == 0, "existing nonblank workspaces must not show the first-run card"

            open_template_library(page)
            page.locator(".template-name-input").fill("Browser Template")
            page.locator(".template-description-input").fill("local browser verification")
            page.locator(".template-tags-input").fill("browser, local")
            page.locator(".template-save-button").click()
            row = page.locator(".template-library-row", has_text="Browser Template")
            row.wait_for(timeout=5000)
            assert re.search(r"\d+ KB", row.locator(".project-row-meta").inner_text())
            page.screenshot(path=str(ARTIFACTS / "01_template_saved.png"), full_page=True)

            with page.expect_download(timeout=8000) as download_info:
                row.locator(".template-export-button").click()
            download = download_info.value
            assert download.suggested_filename.endswith(".bdf-template.zip")
            package_path = tmp_path / "browser-roundtrip.bdf-template.zip"
            download.save_as(package_path)
            assert package_path.is_file()
            import zipfile
            with zipfile.ZipFile(package_path) as archive:
                names = set(archive.namelist())
                assert {"bdf-template.json", "template.json", "project.bdfproj"}.issubset(names)
                packaged_project = archive.read("project.bdfproj").decode("utf-8")
                assert str(tmp_path) not in packaged_project
                assert "bdf-template-asset://" in packaged_project

            row.locator(".template-instantiate-button").click()
            page.wait_for_timeout(1000)
            projects = httpx.get(f"{base}/api/projects", timeout=3, headers=loopback_auth_headers()).json()
            instance_summary = next(item for item in projects if item["title"] == "Browser Template")
            instance = httpx.get(f"{base}/api/projects/{instance_summary['id']}", timeout=3, headers=loopback_auth_headers()).json()
            assert instance["id"] != project.id
            assert instance["metadata"]["template_instance_of"]
            clip_path = Path(instance["tracks"][0]["clips"][0]["path"])
            assert clip_path.is_file()
            assert clip_path != source
            assert page.locator(".title-input").input_value() == "Browser Template"

            # Original mutable media may disappear; the instantiated template copy remains durable.
            source.unlink()
            assert clip_path.is_file()
            page.reload(wait_until="networkidle")
            page.wait_for_timeout(800)
            assert page.locator(".title-input").input_value() == "Browser Template"
            page.screenshot(path=str(ARTIFACTS / "02_template_instantiated.png"), full_page=True)

            open_template_library(page)
            row = page.locator(".template-library-row", has_text="Browser Template")
            row.wait_for(timeout=5000)
            row.locator(".template-delete-button").click()
            page.get_by_test_id("daw-dialog-confirm").click()
            page.wait_for_timeout(700)
            assert page.locator(".template-library-row", has_text="Browser Template").count() == 0
            assert clip_path.is_file(), "template deletion must not delete instantiated project assets"
            assert httpx.get(f"{base}/api/templates", timeout=3, headers=loopback_auth_headers()).json() == []
            page.screenshot(path=str(ARTIFACTS / "03_template_deleted_instance_persistent.png"), full_page=True)

            page.locator(".template-package-input").set_input_files(str(package_path))
            imported_row = page.locator(".template-library-row", has_text="Browser Template")
            imported_row.wait_for(timeout=5000)
            imported_templates = httpx.get(f"{base}/api/templates", timeout=3, headers=loopback_auth_headers()).json()
            assert len(imported_templates) == 1
            assert imported_templates[0]["imported_from_package"] is True
            assert imported_templates[0]["asset_count"] >= 1
            page.screenshot(path=str(ARTIFACTS / "04_template_package_imported.png"), full_page=True)
            imported_row.locator(".template-delete-button").click()
            page.get_by_test_id("daw-dialog-confirm").click()
            page.wait_for_timeout(600)
            assert httpx.get(f"{base}/api/templates", timeout=3, headers=loopback_auth_headers()).json() == []
            assert clip_path.is_file(), "deleting an imported template must not delete existing instance assets"
            overflow = page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth")
            assert overflow <= 1
            results.update({"instance_id": instance["id"], "clip_path": str(clip_path), "clip_exists": clip_path.is_file()})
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
