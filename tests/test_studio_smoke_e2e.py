import json
import os
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from bdf_studio.core.models import Project, Track, TrackType
from bdf_studio.core.project_store import ProjectStore
from tests.browser_utils import default_browser_executable, loopback_auth_headers, open_studio_tab

ROOT = Path(__file__).resolve().parent.parent
ARTIFACTS = ROOT / "artifacts" / "e2e_screenshots" / "studio_smoke"


def wait_health(base: str):
    deadline = time.time() + 10
    while time.time() < deadline:
        try:
            if httpx.get(f"{base}/api/health", timeout=0.5, headers=loopback_auth_headers()).status_code == 200:
                return
        except Exception:
            time.sleep(0.1)
    raise RuntimeError("server did not start")


def wait_for_project(base: str, project_id: str, predicate, timeout: float = 4.0) -> dict:
    deadline = time.time() + timeout
    saved = {}
    while time.time() < deadline:
        saved = httpx.get(f"{base}/api/projects/{project_id}", timeout=2.0, headers=loopback_auth_headers()).json()
        if predicate(saved):
            return saved
        time.sleep(0.1)
    return saved


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_studio_startup_inspector_arrangement_mixer_and_reload_smoke(tmp_path):
    """Fast production-bundle smoke path used by CI before the exhaustive serial sweep."""
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    data = tmp_path / "data"
    project = Project(title="Studio Smoke QA", ppq=480)
    project.add_track(Track(name="Smoke Vocal", type=TrackType.VOCAL, language="zh"))
    project.metadata["playback_loop"] = {"start": 0, "end": 960, "enabled": True}
    store = ProjectStore(data / "projects")
    store.save(project)

    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(data)
    env["BDF_STUDIO_PORT"] = "8990"
    env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = "http://127.0.0.1:8990"
    try:
        wait_health(base)
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            page = browser.new_page(viewport={"width": 1400, "height": 900})
            console_errors = []
            page.on("console", lambda message: console_errors.append(message.text) if message.type == "error" else None)
            # The assertions below use the English labels, whatever language this machine prefers.
            page.add_init_script("localStorage.setItem('bdf_studio_ui_locale', 'en')")
            page.goto(f"{base}/?qa=studio-smoke", wait_until="networkidle")
            page.wait_for_selector(".arrangement-view canvas", timeout=5000)

            # Studio Inspector: switch from the default voice workflow into runtime diagnostics.
            drawer = open_studio_tab(page, "voice")
            assert drawer.locator("#inspector-voice").count() == 1
            drawer = open_studio_tab(page, "system")
            page.wait_for_selector(".sys-diag-panel .sys-diag-card", timeout=5000)
            assert page.locator(".sys-diag-panel").count() == 1
            assert page.locator(".sys-diag-panel .error-banner").count() == 0

            # Export parameters: the drawer exposes real format/range controls rather than only static links.
            drawer = open_studio_tab(page, "export")
            assert drawer.locator("#inspector-export").count() == 1
            assert page.locator(".export-grid .export-button").count() >= 5
            range_select = page.locator(".export-range-control select")
            assert range_select.input_value() == "full"
            range_select.select_option("loop")
            wav_href = page.locator(".export-grid .export-button", has_text="WAV").get_attribute("href")
            assert wav_href and "start_ticks=0" in wav_href and "end_ticks=960" in wav_href
            assert "Loop range active for audio, stems, MIDI, and UFDATA." in page.locator(".export-range-hint").first.inner_text()
            range_select.select_option("full")

            # Arrangement clip editing: double-click empty vocal lane space to create a durable clip.
            box = page.locator(".arrangement-view canvas").bounding_box()
            assert box
            page.mouse.dblclick(box["x"] + 300, box["y"] + 41)
            saved = wait_for_project(base, project.id, lambda doc: len(doc["tracks"][0].get("vocal_clips") or []) == 1)
            assert len(saved["tracks"][0].get("vocal_clips") or []) == 1

            # Note editing: create one note inside the opened clip editor and verify backend state.
            page.wait_for_selector(".piano-roll-canvas", timeout=5000)
            piano = page.locator(".piano-roll-canvas").bounding_box()
            assert piano
            page.mouse.move(piano["x"] + 330, piano["y"] + 128)
            page.mouse.down()
            page.mouse.up()
            page.mouse.down()
            page.mouse.up()
            saved = wait_for_project(base, project.id, lambda doc: len(doc["tracks"][0]["notes"]) == 1)
            assert len(saved["tracks"][0]["notes"]) == 1
            page.keyboard.press("Escape")
            page.wait_for_timeout(180)

            # Mixer and insert-FX channel: open the V2 mixer, open the track FX chain, insert a real effect.
            page.mouse.click(box["x"] + 300, box["y"] + 10)
            page.keyboard.press("m")
            page.wait_for_selector(".mixer-panel", timeout=3000)
            page.locator(".mixer-strip .fx-btn").first.click()
            page.wait_for_selector(".mixer-fx-drawer", timeout=3000)
            page.get_by_title("Insert Vocal EQ").click()
            saved = wait_for_project(
                base,
                project.id,
                lambda doc: bool(doc["tracks"][0]["effects"] and doc["tracks"][0]["effects"][0]["type"] == "vocal_eq"),
            )
            assert saved["tracks"][0]["effects"] and saved["tracks"][0]["effects"][0]["type"] == "vocal_eq"

            # Save/load loop: autosave is asynchronous; reload the production bundle and verify persistence.
            page.wait_for_timeout(500)
            page.reload(wait_until="networkidle")
            page.wait_for_selector(".arrangement-view canvas", timeout=5000)
            reloaded = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
            assert len(reloaded["tracks"][0].get("vocal_clips") or []) == 1
            assert len(reloaded["tracks"][0]["notes"]) == 1
            assert reloaded["tracks"][0]["effects"][0]["type"] == "vocal_eq"
            assert page.locator(".mixer-panel").count() == 1

            ARTIFACTS.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(ARTIFACTS / "01_studio_smoke.png"), full_page=True)
            (ARTIFACTS / "results.json").write_text(json.dumps({"project_id": project.id, "console_errors": console_errors}, indent=2), encoding="utf-8")
            assert not console_errors, console_errors[:3]
            browser.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=4)
        except subprocess.TimeoutExpired:
            server.kill()
