import os
import subprocess
import sys
import time
from pathlib import Path

import httpx
import numpy as np
import pytest
import soundfile as sf

from bdf_studio.core.models import AudioClip, Note, Project, Track, TrackType
from bdf_studio.core.project_store import ProjectStore
from tests.browser_utils import default_browser_executable, loopback_auth_headers

ROOT = Path(__file__).resolve().parent.parent
ARTIFACTS = ROOT / "artifacts" / "e2e_screenshots" / "add_layer_panel_qa"
PPQ = 480
PX_PER_BEAT = 112
LABEL_WIDTH = 0  # the arrangement canvas has no label gutter; the track rail is a separate element


def wait_health(base: str):
    deadline = time.time() + 10
    while time.time() < deadline:
        try:
            if httpx.get(f"{base}/api/health", timeout=0.5, headers=loopback_auth_headers()).status_code == 200:
                return
        except Exception:
            time.sleep(0.1)
    raise RuntimeError("server did not start")


def x_for_tick(ticks: int) -> float:
    return LABEL_WIDTH + (ticks / PPQ) * PX_PER_BEAT


def wait_for(predicate, timeout=20, interval=0.12, message="condition timed out"):
    deadline = time.time() + timeout
    while time.time() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(interval)
    raise AssertionError(message)


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_add_layer_panel_candidates_audition_commit_undo_browser(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    data = tmp_path / "data"
    source = tmp_path / "context.wav"
    sr = 48000
    t = np.arange(sr * 4) / sr
    sf.write(str(source), (0.2 * np.sin(2 * np.pi * 220 * t)).astype(np.float32), sr)
    project = Project(title="Add Layer Panel QA", ppq=480)
    audio = project.add_track(Track(name="Context", type=TrackType.ACCOMPANIMENT))
    audio.clips.append(AudioClip(path=str(source), start_ticks=0, duration_ticks=3840, label="Context clip"))
    vocal = project.add_track(Track(name="Lead", type=TrackType.VOCAL))
    vocal.add_note(Note(start_ticks=960, duration_ticks=960, pitch=60, lyric="你"))
    store = ProjectStore(data / "projects")
    store.save(project)

    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(data)
    env["BDF_STUDIO_PORT"] = "8841"
    env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = "http://127.0.0.1:8841"
    browser = None
    try:
        wait_health(base)
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            page = browser.new_page(viewport={"width": 1400, "height": 900})
            errors = []
            failed_responses = []
            page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
            page.on("response", lambda response: failed_responses.append(f"{response.status} {response.url}") if response.status >= 400 else None)
            page.goto(base + "/?qa=add-layer-panel", wait_until="networkidle")
            page.wait_for_timeout(900)
            box = page.locator(".arrangement-view canvas").bounding_box()
            assert box

            # Exact arrangement selection 1s–2s (960 ticks at the default 120 BPM).
            page.keyboard.down("Alt")
            page.mouse.move(box["x"] + x_for_tick(960), box["y"] + 41)
            page.mouse.down()
            page.mouse.move(box["x"] + x_for_tick(1920), box["y"] + 41, steps=8)
            page.mouse.up()
            page.keyboard.up("Alt")
            page.wait_for_timeout(250)

            page.locator(".add-layer-dock-button").click()
            modal = page.locator(".add-layer-modal")
            assert modal.is_visible()
            assert "1.00s – 2.00s" in modal.locator(".add-layer-selection-info").inner_text()
            assert modal.locator(".add-layer-type-select").input_value() == "backing_vocals"
            assert modal.locator(".add-layer-lyrics-input").is_visible()
            assert modal.locator(".add-layer-context-toggle input").is_checked()

            def comparable_project(payload):
                result = dict(payload)
                result.pop("updated_at", None)
                return result

            pre_generation_project = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
            modal.locator(".add-layer-caption-input").fill("airy supportive backing harmony")
            assert "Generate 2 candidates" in modal.locator(".add-layer-generate-button").inner_text()
            modal.locator(".add-layer-generate-button").click()

            def completed_jobs():
                jobs = httpx.get(f"{base}/api/jobs", headers=loopback_auth_headers()).json()
                add_layer = [job for job in jobs if job.get("mode") == "add_layer" and job.get("project_id") == project.id]
                return add_layer if len(add_layer) == 2 and all(job["status"] == "completed" for job in add_layer) else None

            jobs = wait_for(completed_jobs, message="two Add a Layer candidates did not complete")
            jobs = sorted(jobs, key=lambda job: job["candidate_index"])
            assert len({job["candidate_group_id"] for job in jobs}) == 1
            assert len({job["source_audio"] for job in jobs}) == 1
            assert len({job["output_path"] for job in jobs}) == 2
            for job in jobs:
                assert job["music_track"] == "backing_vocals"
                assert job["lyrics"] == "你"
                assert job["use_full_project_context"] is True
                assert job["start_s"] == pytest.approx(1.0)
                assert job["end_s"] == pytest.approx(2.0)
                assert job["source_start_s"] == pytest.approx(0.0)
                assert job["source_end_s"] == pytest.approx(4.0, abs=0.01)
                assert job["duration_seconds"] == pytest.approx(1.0)
                context_info = sf.info(job["source_audio"])
                assert context_info.frames / context_info.samplerate == pytest.approx(4.0, abs=0.01)
                output_info = sf.info(job["output_path"])
                assert output_info.frames / output_info.samplerate == pytest.approx(1.0, abs=0.01)

            # Completed candidates are durable preview artifacts only: no automatic lane/clip mutation.
            saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
            job_ids = {job["id"] for job in jobs}
            assert not [clip for track in saved["tracks"] for clip in track.get("clips", []) if clip.get("created_by_job_id") in job_ids]
            assert page.locator(".add-layer-candidate").count() == 2
            assert page.locator(".add-layer-isolated-audio").count() == 2

            first_id = jobs[0]["id"]
            second_id = jobs[1]["id"]
            first_row = page.locator(f'.add-layer-candidate[data-job-id="{first_id}"]')
            second_row = page.locator(f'.add-layer-candidate[data-job-id="{second_id}"]')
            first_row.locator(".add-layer-audition-button").click()
            page.wait_for_function("id => window.__bdfStudioAddLayerAudition && window.__bdfStudioAddLayerAudition.jobId === id", arg=first_id)
            page.wait_for_selector(".play-button.playing", timeout=5000)
            page.wait_for_function("id => window.__bdfStudioAddLayerPlayback && window.__bdfStudioAddLayerPlayback.injected === true && window.__bdfStudioAddLayerPlayback.jobId === id", arg=first_id)
            playback = page.evaluate("window.__bdfStudioAddLayerPlayback")
            assert playback["startTicks"] == 960
            assert playback["decodedDurationSeconds"] == pytest.approx(1.0, abs=0.01)
            assert playback["latencyCompensated"] is True

            page.locator('.add-layer-modal .bdf-modal-close').click()
            page.wait_for_function("window.__bdfStudioAddLayerAudition === null")
            page.wait_for_function("window.__bdfStudioAddLayerPlayback && window.__bdfStudioAddLayerPlayback.injected === false")
            assert not [clip for track in httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()["tracks"] for clip in track.get("clips", []) if clip.get("created_by_job_id") in job_ids]
            page.locator(".add-layer-dock-button").click()

            second_row.locator(".add-layer-audition-button").click()
            page.wait_for_function("id => window.__bdfStudioAddLayerAudition && window.__bdfStudioAddLayerAudition.jobId === id", arg=second_id)
            page.wait_for_function("id => window.__bdfStudioAddLayerPlayback && window.__bdfStudioAddLayerPlayback.injected === true && window.__bdfStudioAddLayerPlayback.jobId === id", arg=second_id)
            assert page.locator(".play-button.playing").count() == 1
            assert comparable_project(httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()) == comparable_project(pre_generation_project)

            second_row.locator(".add-layer-audition-button").click()
            page.wait_for_function("window.__bdfStudioAddLayerAudition === null")
            page.wait_for_function("window.__bdfStudioAddLayerPlayback && window.__bdfStudioAddLayerPlayback.injected === false")
            assert not [clip for track in httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()["tracks"] for clip in track.get("clips", []) if clip.get("created_by_job_id") in job_ids]

            first_row.locator(".add-layer-audition-button").click()
            page.wait_for_function("id => window.__bdfStudioAddLayerPlayback && window.__bdfStudioAddLayerPlayback.injected === true && window.__bdfStudioAddLayerPlayback.jobId === id", arg=first_id)
            first_row.locator(".add-layer-commit-button").click()

            def committed_clip():
                saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
                for track in saved["tracks"]:
                    for clip in track.get("clips", []):
                        if clip.get("created_by_job_id") == first_id:
                            return track, clip
                return None

            committed = wait_for(committed_clip, message="committed Add a Layer clip did not appear")
            page.wait_for_function("window.__bdfStudioAddLayerAudition === null")
            page.wait_for_function("window.__bdfStudioAddLayerPlayback && window.__bdfStudioAddLayerPlayback.injected === false")
            track, clip = committed
            assert track["type"] == "accompaniment"
            assert track["name"] == "ACE-Step Backing Vocals"
            assert clip["start_ticks"] == 960
            assert clip["duration_ticks"] == 960
            assert clip["label"] == "Backing Vocals layer"

            page.locator('.add-layer-modal .bdf-modal-close').click()
            assert page.locator('.add-layer-modal').count() == 0
            undo = page.locator('[data-testid="undo-button"]')
            redo = page.locator('button[aria-label="Redo"]')
            wait_for(lambda: undo.is_enabled() and int(undo.get_attribute("data-undo-depth") or "0") > 0, message="commit did not become an undoable project mutation")
            undo.click()
            wait_for(lambda: not committed_clip(), message="undo did not remove the committed Add a Layer clip")
            wait_for(lambda: redo.is_enabled(), message="redo unavailable after undo")
            redo.click()
            wait_for(lambda: bool(committed_clip()), message="redo did not restore the committed Add a Layer clip")

            undo.click()
            wait_for(lambda: not committed_clip(), message="second undo did not remove the committed Add a Layer clip")
            page.locator(".add-layer-dock-button").click()
            reopened_first_row = page.locator(f'.add-layer-candidate[data-job-id="{first_id}"]')
            assert reopened_first_row.locator(".add-layer-commit-button").is_enabled()
            reopened_first_row.locator(".add-layer-commit-button").click()
            recreated = wait_for(lambda: committed_clip(), message="explicit recommit after undo did not recreate the Add a Layer clip")
            assert recreated[1]["id"] != clip["id"]
            page.locator('.add-layer-modal .bdf-modal-close').click()
            wait_for(lambda: undo.is_enabled() and int(undo.get_attribute("data-undo-depth") or "0") > 0, message="explicit recommit after undo did not become undoable")
            undo.click()
            wait_for(lambda: not committed_clip(), message="undo did not remove the recommitted Add a Layer clip")

            ARTIFACTS.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(ARTIFACTS / "01_add_layer_panel_candidates.png"), full_page=True)
            assert page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth") <= 1

            # Reload retention and Chinese/narrow layout: durable candidates remain available even
            # though the transient arrangement selection itself is not persisted.
            page.evaluate("window.localStorage.setItem('bdf_studio_ui_locale', 'zh-CN')")
            page.set_viewport_size({"width": 430, "height": 900})
            page.reload(wait_until="networkidle")
            page.wait_for_timeout(700)
            page.locator(".add-layer-dock-button").click()
            assert "添加层次" in page.locator(".add-layer-modal").inner_text()
            assert "生成 2 个候选" in page.locator(".add-layer-modal").inner_text()
            assert "候选 1" in page.locator(".add-layer-modal").inner_text()
            assert page.locator(".add-layer-candidate").count() == 2
            assert "未选区间" in page.locator(".add-layer-selection-info").inner_text()
            modal_metrics = page.evaluate("""() => {
              const el = document.querySelector('.add-layer-modal')
              return el ? { scrollWidth: el.scrollWidth, clientWidth: el.clientWidth } : null
            }""")
            assert modal_metrics is not None
            assert modal_metrics["scrollWidth"] - modal_metrics["clientWidth"] <= 1
            assert page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth") <= 1
            page.screenshot(path=str(ARTIFACTS / "02_add_layer_panel_zh_narrow.png"), full_page=True)
            assert errors == []
            assert failed_responses == []
            browser.close()
            browser = None
    finally:
        if browser is not None:
            try:
                browser.close()
            except Exception:
                pass
        server.terminate()
        server.wait(timeout=5)
