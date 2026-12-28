import base64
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
from tests.browser_utils import (
    default_browser_executable,
    loopback_auth_headers,
    undo_depth,
    wait_for_clip_error,
    wait_for_undo_ready,
)
from tests.test_audio_file_drag_import import write_wav
from tests.test_ufdata import SAMPLE

ROOT = Path(__file__).resolve().parent.parent
ARTIFACTS = ROOT / "artifacts/e2e_screenshots/mixed_file_batch_drag_qa"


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
def test_mixed_score_audio_arrangement_drag_order_undo_and_rejections(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")
    data = tmp_path / "data"
    project = Project(title="Mixed Batch Drag QA", ppq=480)
    project.add_track(Track(name="Existing", type=TrackType.VOCAL, language="en"))
    store = ProjectStore(data / "projects")
    store.save(project)
    wav = write_wav(tmp_path / "take.wav", 0.5)
    wav_b64 = base64.b64encode(wav.read_bytes()).decode("ascii")
    ufdata_b64 = base64.b64encode(json.dumps(SAMPLE).encode()).decode("ascii")
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(data)
    env["BDF_STUDIO_PORT"] = "8828"
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = "http://127.0.0.1:8828"
    try:
        wait_health(base)
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            page = browser.new_page(viewport={"width": 1400, "height": 900})
            errors = []
            page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
            page.goto(base + "/?qa=mixed-file-batch-drag", wait_until="networkidle")
            page.wait_for_selector(".arrangement-view canvas", timeout=5000)
            page.wait_for_timeout(700)
            initial_undo_depth = undo_depth(page)

            def drop(entries, x=340, y=220):
                page.evaluate(
                    """({entries,x,y})=>{
                  const decode=v=>Uint8Array.from(atob(v),c=>c.charCodeAt(0));
                  const transfer=new DataTransfer();
                  for(const item of entries) transfer.items.add(new File([decode(item.b64)],item.name,{type:item.type}));
                  const canvas=document.querySelector('.arrangement-content'); const rect=canvas.getBoundingClientRect();
                  const init={bubbles:true,cancelable:true,dataTransfer:transfer,clientX:rect.left+x,clientY:rect.top+y};
                  canvas.dispatchEvent(new DragEvent('dragover',init)); canvas.dispatchEvent(new DragEvent('drop',init));
                }""",
                    {"entries": entries, "x": x, "y": y},
                )

            def saved():
                return httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()

            drop(
                [
                    {"name": "take.wav", "type": "audio/wav", "b64": wav_b64},
                    {"name": "choir.ufdata", "type": "application/json", "b64": ufdata_b64},
                ]
            )
            deadline = time.time() + 7
            while time.time() < deadline and len(saved()["tracks"]) != 4:
                time.sleep(0.15)
            current = saved()
            ui_error = page.evaluate("()=>document.querySelector('.clip-tool-error')?.textContent||document.querySelector('.audio-tool-toast')?.textContent||''")
            assert [t["name"] for t in current["tracks"]] == ["Existing", "Audio — take", "Lead", "Harmony"], (ui_error, errors, current["tracks"])
            audio_clip = current["tracks"][1]["clips"][0]
            starts = [audio_clip["start_ticks"]] + [t["notes"][0]["start_ticks"] for t in current["tracks"][2:]]
            assert starts == [starts[0]] * 3
            assert audio_clip["duration_ticks"] > 0
            wait_for_undo_ready(page, initial_undo_depth + 1)
            # Unsupported unrelated payload is loudly rejected without mutation.
            before = saved()
            drop([{"name": "choir.ufdata", "type": "application/json", "b64": ufdata_b64}, {"name": "notes.txt", "type": "text/plain", "b64": base64.b64encode(b'x').decode()}])
            wait_for_clip_error(page, "other file types")
            assert saved()["tracks"] == before["tracks"]
            # Occupied-lane mixed drops remain explicitly unsupported.
            drop(
                [
                    {"name": "take.wav", "type": "audio/wav", "b64": wav_b64},
                    {"name": "choir.ufdata", "type": "application/json", "b64": ufdata_b64},
                ],
                y=75,
            )
            wait_for_clip_error(page, "empty arrangement canvas")
            assert len(saved()["tracks"]) == 4
            def wait_project(predicate, timeout=5.0):
                deadline = time.time() + timeout
                while time.time() < deadline:
                    current = saved()
                    if predicate(current):
                        return current
                    time.sleep(0.15)
                return saved()

            page.keyboard.press("Control+z")
            assert len(wait_project(lambda current: len(current["tracks"]) == 1)["tracks"]) == 1
            page.keyboard.press("Control+Shift+z")
            assert len(wait_project(lambda current: len(current["tracks"]) == 4)["tracks"]) == 4
            page.reload(wait_until="networkidle")
            page.wait_for_timeout(700)
            assert [t["name"] for t in saved()["tracks"]] == ["Existing", "Audio — take", "Lead", "Harmony"]
            ARTIFACTS.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(ARTIFACTS / "01_mixed_file_batch_drag_import.png"), full_page=True)
            assert errors == []
            browser.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=4)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait(timeout=2)
