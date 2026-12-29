import os
import subprocess
import sys
import time
from pathlib import Path

import httpx
import numpy as np
import pytest
import soundfile as sf

from bdf_studio.core.models import AudioClip, Project, Track, TrackType
from bdf_studio.core.project_store import ProjectStore
from tests.browser_utils import default_browser_executable, loopback_auth_headers

ROOT = Path(__file__).resolve().parent.parent
ARTIFACTS = ROOT / "artifacts" / "e2e_screenshots" / "music_enhancer_qa"
PPQ = 480
PX_PER_BEAT = 112
LABEL_WIDTH = 0  # the arrangement canvas has no label gutter; the track rail is a separate element
SR = 48000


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


def wait_for(predicate, timeout=10, interval=0.12, message="condition timed out"):
    deadline = time.time() + timeout
    while time.time() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(interval)
    raise AssertionError(message)


def note_hz(midi: float) -> float:
    return 440.0 * 2 ** ((midi - 69) / 12)


def synth_progression() -> np.ndarray:
    """8-second I-IV-V-I x4 C-major progression with 0.5s chords.

    Windows spanning cadential resolutions (1s-3s) are unambiguous C major while
    remaining close enough to the arrangement start for pixel-exact QA selection.
    """
    parts = []
    for chord in [(48, 60, 64, 67), (53, 65, 69, 72), (55, 67, 71, 74), (48, 60, 64, 67)] * 4:
        t = np.arange(int(0.5 * SR)) / SR
        out = np.zeros_like(t)
        for midi in chord:
            for harmonic, amplitude in ((1, 1.0), (2, 0.3), (3, 0.12)):
                out += amplitude * np.sin(2 * np.pi * note_hz(midi) * harmonic * t)
        parts.append(out / len(chord))
    return (np.concatenate(parts) * 0.2).astype(np.float32)


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_music_enhancer_panel_versions_ab_commit_browser(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    data = tmp_path / "data"
    source = tmp_path / "progression.wav"
    sf.write(str(source), synth_progression(), SR)
    project = Project(title="Music Enhancer QA", ppq=480)
    bed = project.add_track(Track(name="Bed", type=TrackType.ACCOMPANIMENT))
    bed.clips.append(AudioClip(path=str(source), start_ticks=0, duration_ticks=project.seconds_to_ticks(8.0), label="Progression"))
    store = ProjectStore(data / "projects")
    store.save(project)

    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(data)
    env["BDF_STUDIO_PORT"] = "8843"
    env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = "http://127.0.0.1:8843"
    browser = None
    try:
        wait_health(base)
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            page = browser.new_page(viewport={"width": 1400, "height": 900})
            errors = []

            def capture_console(message):
                # The deliberate drift-rejection probe expects a 422 from the commit endpoint;
                # Chromium still logs that handled rejection as a resource error.
                if message.type != "error":
                    return
                location = message.location or {}
                url = str(location.get("url", ""))
                if "/render/music-enhance/" in url and url.endswith("/commit"):
                    return
                errors.append(message.text)

            failed_responses = []
            page.on("console", capture_console)
            # Only the deliberate drift-probe commit is expected to fail (422); every other
            # response in the workflow must succeed, so the filter matches exactly that shape.
            page.on("response", lambda response: failed_responses.append(f"{response.status} {response.url}") if response.status >= 400 and not (response.status == 422 and "/render/music-enhance/" in response.url and response.url.endswith("/commit")) else None)
            page.goto(base + "/?qa=music-enhancer-panel", wait_until="networkidle")
            page.wait_for_timeout(900)
            box = page.locator(".arrangement-view canvas").bounding_box()
            assert box

            def select_range(start_tick: int, end_tick: int):
                page.keyboard.down("Alt")
                page.mouse.move(box["x"] + x_for_tick(start_tick), box["y"] + 41)
                page.mouse.down()
                page.mouse.move(box["x"] + x_for_tick(end_tick), box["y"] + 41, steps=8)
                page.mouse.up()
                page.keyboard.up("Alt")
                page.wait_for_timeout(250)

            # Exact arrangement selection 1s–3s at the default 120 BPM spans cadential
            # resolutions of the progression, so key detection is genuinely confident.
            select_range(960, 2880)

            page.locator(".enhancer-dock-button").click()
            modal = page.locator(".music-enhancer-modal")
            assert modal.is_visible()
            summary = modal.locator(".add-layer-selection-info").inner_text()
            assert "1.00s – 3.00s" in summary
            assert "2.00s" in summary

            # Read-only analysis preview truthfully shows the exact generation conditioning.
            analysis_line = modal.locator('[data-testid="enhancer-analysis"]')
            wait_for(lambda: "Detected C major" in analysis_line.inner_text(), message="analysis preview never detected C major")
            assert "120 BPM" in analysis_line.inner_text()
            # The preview no longer says "injected into generation"; the job assertions below prove the
            # detected key and project BPM reach the generation request.

            # Style is required: empty caption surfaces a validation error instead of generating.
            modal.locator(".enhancer-generate-button").click()
            assert "target style" in modal.locator(".add-layer-error").inner_text().lower()
            assert not httpx.get(f"{base}/api/jobs", headers=loopback_auth_headers()).json()

            # Preset chips fill the editable caption rather than hiding fixed style text.
            modal.locator(".enhancer-preset-chip").first.click()
            caption_text = modal.locator(".enhancer-caption-input").input_value()
            assert "polished modern pop" in caption_text
            modal.locator(".enhancer-consistency-slider").fill("0.7")

            def enhance_jobs():
                return [row for row in httpx.get(f"{base}/api/jobs", headers=loopback_auth_headers()).json() if row.get("mode") == "music_enhance" and row.get("project_id") == project.id]

            # Three versions snapshotting the same original arrangement state.
            for expected_count in (1, 2, 3):
                modal.locator(".enhancer-generate-button").click()
                wait_for(lambda n=expected_count: len(enhance_jobs()) >= n, message=f"enhancement job {expected_count} was not created")

            def all_completed():
                rows = enhance_jobs()
                return rows if len(rows) == 3 and all(row["status"] == "completed" for row in rows) else None

            jobs = wait_for(all_completed, timeout=30, message="enhancement jobs did not complete")
            first, second, third = sorted(jobs, key=lambda row: row["created_at"])
            for job in jobs:
                assert job["enhance_bpm"] == 120
                assert job["enhance_key"] == "C major"
                assert job["enhance_key_source"] == "detected"
                assert job["enhance_key_confidence"] >= 0.5
                assert job["cover_strength"] == pytest.approx(0.7)
                assert job["start_s"] == pytest.approx(1.0)
                assert job["end_s"] == pytest.approx(3.0)
                assert job["enhance_source_snapshot"]["audio_clip_ids"]
                mixture_info = sf.info(job["source_audio"])
                assert mixture_info.frames / mixture_info.samplerate == pytest.approx(2.0, abs=0.01)
                output_info = sf.info(job["output_path"])
                assert output_info.frames / output_info.samplerate == pytest.approx(2.0, abs=0.01)

            # Completion is non-mutating: the arrangement gains no clips or tracks.
            saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
            assert len(saved["tracks"]) == 1
            assert not [clip for track in saved["tracks"] for clip in track.get("clips", []) if clip.get("created_by_job_id")]

            # Durable version rows with truthful conditioning metadata.
            wait_for(lambda: page.locator(".enhancer-version").count() == 3, message="version rows did not appear")
            first_row = page.locator(f'.enhancer-version[data-job-id="{first["id"]}"]')
            meta = first_row.locator(".enhancer-version-meta").inner_text()
            assert "120 BPM" in meta
            assert "C major" in meta
            assert "70% consistency" in meta

            # Synchronized A/B comparison: both sides load, position advances, sides toggle.
            first_row.locator(".enhancer-compare-button").click()
            player = page.locator('[data-testid="enhancer-ab-player"]')
            wait_for(lambda: player.count() == 1, message="A/B player did not load")
            assert first_row.locator(".enhancer-ab-b.active").count() == 1
            first_position = float((first_row.locator(".enhancer-ab-position").inner_text() or "0").removesuffix("s"))
            wait_for(lambda: float((first_row.locator(".enhancer-ab-position").inner_text() or "0").removesuffix("s")) > first_position + 0.15, message="comparison position did not advance")
            first_row.locator(".enhancer-ab-a").click()
            assert first_row.locator(".enhancer-ab-a.active").count() == 1
            assert first_row.locator(".enhancer-ab-b.active").count() == 0
            first_row.locator(".enhancer-ab-stop").click()
            assert page.locator('[data-testid="enhancer-ab-player"]').count() == 0

            def committed_clip(job_id):
                saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
                found = []
                for track in saved["tracks"]:
                    for clip in track.get("clips", []):
                        if clip.get("created_by_job_id") == job_id:
                            found.append((track, clip))
                return found

            # Place version 1 as a new comparison track: arrangement otherwise untouched, undoable.
            first_row.locator(".enhancer-place-new-track").click()
            wait_for(lambda: len(committed_clip(first["id"])) == 1, message="new-track enhancement clip did not appear")
            track, clip = committed_clip(first["id"])[0]
            assert track["type"] == "audio"
            assert track["created_by_job_id"] == first["id"]
            assert clip["start_ticks"] == 960
            assert clip["duration_ticks"] == 1920
            saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
            assert len(saved["tracks"]) == 2
            bed_after = next(item for item in saved["tracks"] if item["id"] == bed.id)
            assert len(bed_after["clips"]) == 1  # original clip untouched by new-track placement
            wait_for(lambda: first_row.locator(".add-layer-committed-pill").count() == 1, message="placed pill did not appear")
            assert first_row.locator(".enhancer-place-new-track").is_disabled()
            assert first_row.locator(".enhancer-place-replace").is_disabled()

            # The transport undo button lives behind the modal backdrop, so undo/redo is
            # verified with the panel closed and the panel reopened afterwards — versions
            # are durable job state and survive the round trip.
            page.locator('.music-enhancer-modal .bdf-modal-close').click()
            wait_for(lambda: page.locator('.music-enhancer-modal').count() == 0, message="panel did not close")
            undo = page.locator('[data-testid="undo-button"]')
            redo = page.locator('button[aria-label="Redo"]')
            wait_for(lambda: undo.is_enabled() and int(undo.get_attribute("data-undo-depth") or "0") > 0, message="new-track commit did not become undoable")
            undo.click()
            wait_for(lambda: not committed_clip(first["id"]), message="undo did not remove the comparison track clip")
            wait_for(lambda: redo.is_enabled(), message="redo unavailable after undo")
            redo.click()
            wait_for(lambda: len(committed_clip(first["id"])) == 1, message="redo did not restore the comparison track clip")
            # Return the arrangement to its snapshotted state so version 2's replace validates.
            undo.click()
            wait_for(lambda: not committed_clip(first["id"]), message="second undo did not restore the pristine arrangement")
            page.locator(".enhancer-dock-button").click()
            wait_for(lambda: page.locator(".enhancer-version").count() == 3, message="versions did not survive panel reopen")

            # Replace with version 2: the original clip splits exactly around the selection
            # and the enhanced mixture sits exactly at the selection start on a fresh track.
            second_row = page.locator(f'.enhancer-version[data-job-id="{second["id"]}"]')
            second_row.locator(".enhancer-place-replace").click()
            second_row.locator(".enhancer-replace-confirm-banner").wait_for(state="visible", timeout=5000)
            second_row.locator(".enhancer-place-replace-confirm").click()

            def replacement_state():
                saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
                bed_now = next((item for item in saved["tracks"] if item["id"] == bed.id), None)
                clips = committed_clip(second["id"])
                if bed_now and len(bed_now.get("clips", [])) == 2 and clips:
                    return saved, bed_now, clips[0]
                return None

            replaced = wait_for(replacement_state, message="replace did not split the original clip")
            saved_after, bed_replaced, (_replace_track, replace_clip) = replaced
            pieces = sorted((item["start_ticks"], item["duration_ticks"]) for item in bed_replaced["clips"])
            total_ticks = project.seconds_to_ticks(8.0)
            assert pieces == [(0, 960), (2880, total_ticks - 2880)]
            assert replace_clip["start_ticks"] == 960
            assert replace_clip["duration_ticks"] == 1920
            assert _replace_track["created_by_job_id"] == second["id"]

            # Replacement is one undoable project mutation: undo restores the untouched
            # original clip and removes the enhanced placement; redo reapplies both exactly.
            page.locator('.music-enhancer-modal .bdf-modal-close').click()
            wait_for(lambda: page.locator('.music-enhancer-modal').count() == 0, message="panel did not close for replace undo")
            wait_for(lambda: undo.is_enabled() and int(undo.get_attribute("data-undo-depth") or "0") > 0, message="replace commit did not become undoable")
            undo.click()

            def restored_original():
                saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
                bed_now = next((item for item in saved["tracks"] if item["id"] == bed.id), None)
                if bed_now and len(bed_now.get("clips", [])) == 1 and bed_now["clips"][0]["duration_ticks"] == total_ticks and not committed_clip(second["id"]):
                    return bed_now
                return None

            wait_for(restored_original, message="undo did not restore the original clip and remove the replacement")
            wait_for(lambda: redo.is_enabled(), message="redo unavailable after replace undo")
            redo.click()
            wait_for(lambda: replacement_state(), message="redo did not reapply the replacement")
            page.locator(".enhancer-dock-button").click()
            wait_for(lambda: page.locator(".enhancer-version").count() == 3, message="versions did not survive replace-undo reopen")

            # Drift rejection: version 3 snapshotted the same original contributors, but they
            # no longer exist after version 2's replacement — replace must reject loudly.
            third_row = page.locator(f'.enhancer-version[data-job-id="{third["id"]}"]')
            third_row.locator(".enhancer-place-replace").click()
            third_row.locator(".enhancer-replace-confirm-banner").wait_for(state="visible", timeout=5000)
            third_row.locator(".enhancer-place-replace-confirm").click()

            def drift_error():
                alert = modal.locator(".add-layer-error")
                return alert.inner_text() if alert.count() and "changed since this enhancement" in alert.inner_text() else None

            wait_for(drift_error, message="drifted replace did not reject loudly")
            assert not committed_clip(third["id"])
            # Recovery per the error guidance: the same version can still be placed on a new track.
            third_row.locator(".enhancer-place-new-track").click()
            wait_for(lambda: len(committed_clip(third["id"])) == 1, message="new-track recovery placement did not appear")
            assert committed_clip(third["id"])[0][1]["start_ticks"] == 960

            ARTIFACTS.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(ARTIFACTS / "01_music_enhancer_versions.png"), full_page=True)
            assert page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth") <= 1

            # Chinese narrow layout: full workflow copy localized without overflow, and durable
            # versions survive reload even though the transient selection does not. The panel is
            # opened before narrowing because the pre-existing floating dock capsules physically
            # overlap below ~670px viewport width (unchanged by this milestone).
            page.evaluate("window.localStorage.setItem('bdf_studio_ui_locale', 'zh-CN')")
            page.reload(wait_until="networkidle")
            page.wait_for_timeout(700)
            page.locator(".enhancer-dock-button").click()
            wait_for(lambda: page.locator(".music-enhancer-modal").count() == 1, message="panel did not reopen after reload")
            assert page.locator(".enhancer-version").count() == 3
            page.set_viewport_size({"width": 430, "height": 900})
            page.wait_for_timeout(400)
            zh_text = page.locator(".music-enhancer-modal").inner_text()
            assert "生成增强" in zh_text or "增强" in zh_text
            modal_metrics = page.evaluate("""() => {
              const el = document.querySelector('.music-enhancer-modal')
              return el ? { scrollWidth: el.scrollWidth, clientWidth: el.clientWidth } : null
            }""")
            assert modal_metrics is not None
            assert modal_metrics["scrollWidth"] - modal_metrics["clientWidth"] <= 1
            assert page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth") <= 1
            page.screenshot(path=str(ARTIFACTS / "02_music_enhancer_zh_narrow.png"), full_page=True)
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
