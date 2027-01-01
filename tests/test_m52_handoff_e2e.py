import json
import os
import socket
import subprocess
import sys
import time
import zipfile
from pathlib import Path

import httpx
import numpy as np
import pytest
import soundfile as sf

from bdf_studio.core.models import AudioClip, TrackType
from bdf_studio.core.project_store import ProjectStore
from tests.browser_utils import default_browser_executable, loopback_auth_headers, open_studio_tab

ROOT = Path(__file__).resolve().parent.parent
ARTIFACTS = ROOT / "artifacts" / "e2e_screenshots" / "m52_handoff"


def wait_health(base: str):
    deadline = time.time() + 12
    while time.time() < deadline:
        try:
            if httpx.get(f"{base}/api/health", timeout=0.5, headers=loopback_auth_headers()).status_code == 200:
                return
        except Exception:
            time.sleep(0.1)
    raise RuntimeError("server did not start")


def wait_for(predicate, timeout=8.0, interval=0.12, message="condition timed out"):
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


def write_tone(path: Path, seconds=0.7, frequency=440.0):
    path.parent.mkdir(parents=True, exist_ok=True)
    rate = 48000
    times = np.arange(int(rate * seconds), dtype=np.float32) / rate
    data = 0.16 * np.sin(2 * np.pi * frequency * times)
    sf.write(str(path), data.astype(np.float32), rate, subtype="PCM_24")
    return path


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_m52_handoff_panel_watcher_clip_context_copy_drag_and_manual_import(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    data = tmp_path / "data"
    source = write_tone(data / "uploads" / "source tone.wav", seconds=0.7)
    store = ProjectStore(data / "projects")
    project = store.create("M5.2 Handoff QA")
    track = project.tracks[0]
    track.name = "Audio Lane"
    track.type = TrackType.AUDIO
    clip = AudioClip(path=str(source), start_ticks=0, duration_ticks=480, label="Lead Take")
    track.clips.append(clip)
    project.save(store.path_for(project.id))

    handoff = tmp_path / "DAW Handoff Folder"
    handoff.mkdir()
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(data)
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    env["BDF_STUDIO_PORT"] = str(port)
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    stdout = open(ARTIFACTS / f"server-{port}.stdout.log", "w")
    stderr = open(ARTIFACTS / f"server-{port}.stderr.log", "w")
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=stdout, stderr=stderr)
    base = f"http://127.0.0.1:{port}"
    try:
        wait_health(base)
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--autoplay-policy=no-user-gesture-required", "--mute-audio"])
            try:
                context = browser.new_context(viewport={"width": 1280, "height": 860}, locale="en-US", permissions=["clipboard-read", "clipboard-write"])
                page = context.new_page()
                console_errors = []
                page.on("console", lambda message: console_errors.append(message.text) if message.type == "error" else None)
                page.goto(f"{base}/?m52-handoff={time.time()}", wait_until="networkidle")
                page.wait_for_selector(".arrangement-view canvas", timeout=7000)

                # Stage 4A: the Studio drawer opens from the inspector nav, and the handoff panel starts collapsed.
                open_studio_tab(page, "export")
                page.wait_for_selector("[data-testid='handoff-panel']", timeout=5000)
                panel = page.locator("[data-testid='handoff-panel']")
                if panel.locator("[data-testid='handoff-expand-toggle']").get_attribute("aria-expanded") != "true":
                    panel.locator("[data-testid='handoff-expand-toggle']").click()
                panel.locator("[data-testid='handoff-directory-input']").wait_for(timeout=3000)

                panel.locator("[data-testid='handoff-directory-input']").fill(str(handoff))
                panel.locator("button", has_text="Use folder").click()
                wait_for(lambda: httpx.get(f"{base}/api/handoff/status", timeout=1, headers=loopback_auth_headers()).json()["directory_valid"], timeout=4, message="handoff directory was not accepted")
                panel.locator("[data-testid='handoff-enabled-toggle']").check()
                wait_for(lambda: httpx.get(f"{base}/api/handoff/status", timeout=1, headers=loopback_auth_headers()).json()["settings"]["enabled"], timeout=4, message="handoff was not enabled")
                scan_button = panel.locator("[data-testid='handoff-scan-button']")
                wait_for(lambda: scan_button.is_enabled(), timeout=4, message="handoff scan button did not become enabled")
                scan_button.click()
                wait_for(lambda: "no new stable external audio" in panel.inner_text().lower(), timeout=4, message="manual hotfolder scan did not complete before background watching was enabled")
                panel.locator("[data-testid='handoff-watch-toggle']").check()
                wait_for(lambda: httpx.get(f"{base}/api/handoff/status", timeout=1, headers=loopback_auth_headers()).json()["watcher_running"], timeout=4, message="hotfolder watcher did not start")
                assert "Ready" in panel.locator("[data-testid='handoff-status']").inner_text()

                # Establish the truthful initial-directory baseline, then verify the
                # background watcher—not a test-only endpoint—surfaces a stable external file.
                baseline = httpx.post(f"{base}/api/handoff/scan", timeout=2, headers=loopback_auth_headers()).json()
                assert baseline["detected"] == []
                write_tone(handoff / "external rough mix.wav", seconds=0.2, frequency=330)
                wait_for(
                    lambda: "external rough mix.wav" in panel.locator("[data-testid='handoff-hotfolder-list']").inner_text() if panel.locator("[data-testid='handoff-hotfolder-list']").count() else None,
                    timeout=8,
                    message="background hotfolder watcher never surfaced the stable external WAV",
                )
                wait_for(
                    lambda: "external rough mix.wav" in page.locator("[data-testid='handoff-global-hint']").inner_text() if page.locator("[data-testid='handoff-global-hint']").count() else None,
                    timeout=3,
                    message="SSE did not surface a global non-mutating hotfolder hint",
                )

                panel.locator("[data-testid='handoff-package-button']").click()
                page.wait_for_selector("[data-testid='handoff-artifact-result']", timeout=15000)
                package_dir = next(handoff.glob("*_handoff"))
                manifest_path = package_dir / "handoff_manifest.json"
                wait_for(lambda: manifest_path.exists(), timeout=4, message="handoff package manifest missing")
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                roles = {row["role"] for row in manifest["files"]}
                assert {"master_wav", "project_midi", "lyrics_lrc"}.issubset(roles)
                assert next(package_dir.glob("*.wav")).stat().st_size > 1000
                assert not list(handoff.rglob("*.tmp"))

                panel.locator("[data-testid='handoff-stems-button']").click()
                wait_for(lambda: list(handoff.glob("*_stems.zip")), timeout=10, message="stems handoff ZIP missing")
                with zipfile.ZipFile(list(handoff.glob("*_stems.zip"))[0]) as archive:
                    assert archive.testzip() is None
                    assert archive.namelist()

                panel.locator("[data-testid='handoff-clip-button']").click()
                wait_for(lambda: "Lead_Take" in panel.locator("[data-testid='handoff-real-path']").inner_text(), timeout=8, message="clip handoff action did not finish")
                clip_artifact = next(path for path in handoff.glob("*Lead_Take*.wav") if not path.name.startswith("."))
                real_path = panel.locator("[data-testid='handoff-real-path']").inner_text()
                assert real_path == str(clip_artifact.resolve())

                panel.locator("[data-testid='handoff-copy-path-button']").click()
                copied = page.evaluate("() => navigator.clipboard.readText()")
                assert copied == str(clip_artifact.resolve())
                drag = page.evaluate(
                    """() => {
                      const anchor = document.querySelector('[data-testid="handoff-drag-out"]')
                      const transfer = new DataTransfer()
                      const event = new DragEvent('dragstart', { bubbles: true, cancelable: true, dataTransfer: transfer })
                      anchor.dispatchEvent(event)
                      return {
                        downloadUrl: transfer.getData('DownloadURL'),
                        text: transfer.getData('text/plain'),
                        uri: transfer.getData('text/uri-list'),
                      }
                    }"""
                )
                assert drag["text"] == str(clip_artifact.resolve())
                assert drag["downloadUrl"].startswith("audio/wav:")
                assert "/api/handoff/file?path=" in drag["downloadUrl"]
                assert drag["uri"].startswith(base)
                download_url = page.locator("[data-testid='handoff-drag-out']").get_attribute("href")
                response = httpx.get(f"{base}{download_url}", timeout=3, headers=loopback_auth_headers())
                assert response.status_code == 200
                assert response.content == clip_artifact.read_bytes()

                # Manual hotfolder import is explicit and project-mutating only when clicked.
                panel.locator("[data-testid='handoff-import-incoming-button']").first.click()
                wait_for(
                    lambda: (lambda payload: payload if any("external rough mix" in (clip_row.get("label") or "") for track_row in payload.get("tracks", []) for clip_row in track_row.get("clips", [])) else None)(httpx.get(f"{base}/api/projects/{project.id}", timeout=1, headers=loopback_auth_headers()).json()),
                    timeout=8,
                    message="explicit hotfolder import did not place the external audio in the project",
                )

                # The arrangement context menu performs the same real clip atom; remove
                # the prior deterministic artifact first so this cannot be a false positive.
                clip_artifact.unlink()
                canvas = page.locator(".arrangement-view canvas").first
                canvas.click(position={"x": 110, "y": 55}, button="right")
                page.wait_for_selector(".arrangement-context-menu", timeout=3000)
                page.locator("[data-testid='arrangement-handoff-clip']").click()
                wait_for(lambda: [path for path in handoff.glob("*Lead_Take*.wav") if not path.name.startswith(".")], timeout=8, message="context-menu clip handoff did not recreate the WAV")
                context_artifact = next(path for path in handoff.glob("*Lead_Take*.wav") if not path.name.startswith("."))
                metadata = json.loads(context_artifact.with_name(f"{context_artifact.stem}.handoff.json").read_text(encoding="utf-8"))
                assert metadata["frames"] == 24000
                assert metadata["includes"]["track_insert_effects"] is False
                data_out, rate = sf.read(str(context_artifact))
                assert rate == 48000 and len(data_out) == 24000

                # BDF Studio-generated WAV artifacts carry metadata/manifest boundaries and
                # must not be re-reported as external incoming audio by the watcher.
                time.sleep(2.4)
                status = httpx.get(f"{base}/api/handoff/status", timeout=2, headers=loopback_auth_headers()).json()
                incoming_names = [row["file_name"] for row in status["recent_hotfolder"]]
                assert "external rough mix.wav" in incoming_names
                assert not any("Lead_Take" in name or name == "M5_2_Handoff_QA.wav" for name in incoming_names)
                assert not list(handoff.rglob("*.tmp"))

                if page.locator('[data-testid="handoff-panel"]').count() == 0:
                    open_studio_tab(page, "export")
                    page.wait_for_selector('[data-testid="handoff-panel"]', timeout=4000)

                # The handoff surface is bilingual and remains usable in a narrow
                # inspector rather than relying on English-only fixed-width copy.
                page.locator(".lang-toggle").click()
                page.wait_for_function("document.documentElement.lang === 'zh-CN'", timeout=5000)
                page.set_viewport_size({"width": 1100, "height": 820})
                panel = page.locator("[data-testid='handoff-panel']")
                assert "DAW 交接" in panel.inner_text()
                assert "目录收到外部音频时提醒" in panel.inner_text()  # watch toggle label since Stage 4A
                assert "导出工程交接包" in panel.inner_text()
                toggle = panel.locator("[data-testid='handoff-expand-toggle']")
                assert toggle.get_attribute("aria-expanded") == "true"
                toggle.click()
                wait_for(lambda: toggle.get_attribute("aria-expanded") == "false", timeout=4, message="handoff panel did not collapse on manual toggle")
                assert "目录收到外部音频时提醒" not in panel.inner_text()
                toggle.click()
                wait_for(lambda: toggle.get_attribute("aria-expanded") == "true", timeout=4, message="handoff panel did not re-expand on manual toggle")
                assert "目录收到外部音频时提醒" in panel.inner_text()
                assert panel.evaluate("el => el.scrollWidth - el.clientWidth") <= 2
                page.screenshot(path=str(ARTIFACTS / "m52-handoff-export-panel.png"), full_page=True)
                assert not [message for message in console_errors if "favicon" not in message]
                context.close()
            finally:
                browser.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=5)
        except subprocess.TimeoutExpired:
            server.kill()
        stdout.close()
        stderr.close()
