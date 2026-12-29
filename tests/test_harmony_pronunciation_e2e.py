import json
import os
import subprocess
import sys
import time
from pathlib import Path

import httpx
import numpy as np
import pytest
import soundfile as sf

from bdf_studio.core.models import ChordClip, ChordEvent, Note, Project, Track
from bdf_studio.core.phonemes import ensure_note_phonemes
from bdf_studio.core.project_store import ProjectStore
from bdf_studio.core.render_fingerprint import vocal_render_input_hash
from tests.browser_utils import default_browser_executable, loopback_auth_headers

ROOT = Path(__file__).resolve().parent.parent
ARTIFACTS = ROOT / "artifacts" / "e2e_screenshots" / "harmony_pronunciation_qa"


def wait_health(base: str):
    deadline = time.time() + 10
    while time.time() < deadline:
        try:
            if httpx.get(f"{base}/api/health", timeout=0.5, headers=loopback_auth_headers()).status_code == 200:
                return
        except Exception:
            time.sleep(0.1)
    raise RuntimeError("server did not start")


def wait_note_symbols(base: str, project_id: str, track_id: str, note_id: str, expected: list[str], timeout=6.0):
    deadline = time.time() + timeout
    seen = None
    while time.time() < deadline:
        project = httpx.get(f"{base}/api/projects/{project_id}", timeout=3, headers=loopback_auth_headers()).json()
        track = next(item for item in project["tracks"] if item["id"] == track_id)
        note = next(item for item in track["notes"] if item["id"] == note_id)
        seen = [item["symbol"] for item in note["phonemes"]]
        if seen == expected:
            return project
        time.sleep(0.15)
    raise AssertionError(f"note symbols did not become {expected}: last={seen}")


def wait_track_count(base: str, project_id: str, count: int, timeout=6.0):
    deadline = time.time() + timeout
    project = None
    while time.time() < deadline:
        project = httpx.get(f"{base}/api/projects/{project_id}", timeout=3, headers=loopback_auth_headers()).json()
        if len(project["tracks"]) == count:
            return project
        time.sleep(0.15)
    raise AssertionError(f"track count did not become {count}: last={len(project['tracks']) if project else None}")


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_m22_pronunciation_quick_pick_and_harmony_browser(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    data = tmp_path / "data"
    data.mkdir()
    render = data / "lead-render.wav"
    sr = 22050
    sf.write(str(render), np.zeros(sr // 4, dtype=np.float32), sr, subtype="PCM_24")

    project = Project(title="M2.2 QA", bpm=120)
    mandarin = project.add_track(Track(name="Lead", language="zh"))
    mandarin_note = mandarin.add_note(Note(start_ticks=0, duration_ticks=480, pitch=72, lyric="行"))
    ensure_note_phonemes(mandarin_note, "zh", project.tick_duration_seconds(0, 480) * 1000.0)
    mandarin.render_path = str(render)
    mandarin.render_fingerprint = vocal_render_input_hash(project, mandarin)

    cantonese = project.add_track(Track(name="Cantonese", language="yue"))
    cantonese_note = cantonese.add_note(Note(start_ticks=0, duration_ticks=480, pitch=74, lyric="行"))
    ensure_note_phonemes(cantonese_note, "yue", project.tick_duration_seconds(0, 480) * 1000.0)
    project.chord_track.clips.append(ChordClip(
        start_ticks=0,
        duration_ticks=960,
        chords=[ChordEvent(start_ticks=0, duration_ticks=960, root=0, quality="major")],
    ))
    store = ProjectStore(data / "projects")
    store.save(project)

    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(data)
    env["BDF_STUDIO_PORT"] = "8863"
    env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = "http://127.0.0.1:8863"
    results = {"console_errors": []}
    try:
        wait_health(base)
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            page = browser.new_page(viewport={"width": 1400, "height": 900}, locale="en-US")
            errors = []
            page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
            page.goto(base, wait_until="networkidle")
            page.wait_for_selector(".piano-roll-canvas", timeout=8000)
            assert page.locator(".stale-render-badge").count() == 0, "matching initial render fingerprint must start fresh"

            box = page.locator(".piano-roll-canvas").bounding_box()
            assert box

            def note_point(start_ticks: int, pitch: int):
                return (
                    box["x"] + 64 + (start_ticks / project.ppq) * 112 + 48,
                    box["y"] + 30 + (79 - pitch) * 15 + 7.5,
                )

            # Mandarin right-click picker: real heteronyms are listed, the missing
            # phoneset reading is visibly disabled, and a renderable choice is applied.
            x, y = note_point(0, 72)
            page.mouse.click(x, y, button="right")
            page.locator(".piano-context-menu button", has_text="Phonemes").click()
            page.wait_for_selector('[data-testid="pronunciation-candidates"] .pronunciation-candidate', timeout=6000)
            panel_text = page.locator('[data-testid="pronunciation-candidates"]').inner_text()
            assert "xíng" in panel_text and "háng" in panel_text and "héng" in panel_text
            assert "hang4" in panel_text
            disabled = page.locator('.pronunciation-candidate[disabled]')
            assert disabled.count() == 1
            assert "hang4" in disabled.inner_text()
            page.screenshot(path=str(ARTIFACTS / "01_mandarin_pronunciation_candidates.png"))
            page.locator(".pronunciation-candidate", has_text="háng").click()
            wait_note_symbols(base, project.id, mandarin.id, mandarin_note.id, ["zh_hang2"])
            page.wait_for_selector(".stale-render-badge", timeout=5000)
            page.screenshot(path=str(ARTIFACTS / "02_pronunciation_override_stale.png"))

            # Reset uses the same server atom and restores the original fingerprint freshness.
            page.mouse.click(x, y, button="right")
            page.locator(".piano-context-menu button", has_text="Phonemes").click()
            page.locator(".phoneme-actions button", has_text="Reset auto").click()
            wait_note_symbols(base, project.id, mandarin.id, mandarin_note.id, ["ɕ", "iŋ"])
            page.wait_for_timeout(500)
            assert page.locator(".stale-render-badge").count() == 0, "resetting to the original automatic reading must clear the stale badge"

            # Cantonese uses the attested rime-cantonese alternatives rather than a one-reading API.
            page.locator(".track-card").nth(1).locator(".track-name").click()
            page.wait_for_timeout(250)
            box = page.locator(".piano-roll-canvas").bounding_box()
            assert box
            x, y = note_point(0, 74)
            page.mouse.click(x, y, button="right")
            page.locator(".piano-context-menu button", has_text="Phonemes").click()
            page.wait_for_selector('[data-testid="pronunciation-candidates"] .pronunciation-candidate', timeout=6000)
            yue_text = page.locator('[data-testid="pronunciation-candidates"]').inner_text()
            assert "hong6" in yue_text and "haang4" in yue_text and "hang4" in yue_text
            assert page.locator('.pronunciation-candidate[disabled]').count() >= 2
            page.screenshot(path=str(ARTIFACTS / "03_cantonese_pronunciation_candidates.png"))
            page.locator(".pronunciation-candidate", has_text="haang4").click()
            wait_note_symbols(base, project.id, cantonese.id, cantonese_note.id, ["yue_haang4"])
            page.locator('button[aria-label="Close phoneme editor"]').click()

            # Alt+P is a real shortcut path to the same dictionary picker for the selected note.
            page.keyboard.press("Alt+P")
            page.wait_for_selector('[data-testid="pronunciation-candidates"] .pronunciation-candidate', timeout=6000)
            assert "haang4" in page.locator('[data-testid="pronunciation-candidates"]').inner_text()
            page.locator('button[aria-label="Close phoneme editor"]').click()

            # Harmony creation is nondestructive and produces a normal editable vocal track.
            page.locator(".track-card").first.click(button="right")
            page.get_by_role("menuitem", name="Create harmony…").click()
            page.wait_for_selector('[data-testid="harmony-dialog"]', timeout=5000)
            dialog_text = page.locator('[data-testid="harmony-dialog"]').inner_text()
            assert "Upper third" in dialog_text and "Voice delay" in dialog_text and "Fallback key" in dialog_text
            assert "never overwrites the source melody" in dialog_text
            page.locator('input[aria-label="Harmony voice delay"]').evaluate("""el => {
              const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set
              setter.call(el, '24')
              el.dispatchEvent(new Event('input', { bubbles: true }))
              el.dispatchEvent(new Event('change', { bubbles: true }))
            }""")
            page.locator('input[aria-label="Harmony volume"]').evaluate("""el => {
              const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set
              setter.call(el, '0.5')
              el.dispatchEvent(new Event('input', { bubbles: true }))
              el.dispatchEvent(new Event('change', { bubbles: true }))
            }""")
            assert "Voice delay 24 ticks" in page.locator('[data-testid="harmony-dialog"]').inner_text()
            page.screenshot(path=str(ARTIFACTS / "04_harmony_dialog.png"))
            page.get_by_role("button", name="Create harmony", exact=True).click()
            page.wait_for_selector('[data-testid="harmony-dialog"]', state="detached", timeout=5000)
            saved = wait_track_count(base, project.id, 3)
            harmony = saved["tracks"][1]
            assert harmony["name"] == "Lead +3rd"
            assert harmony["type"] == "vocal"
            assert harmony["volume"] == pytest.approx(0.5)
            assert harmony["notes"][0]["pitch"] == 76
            assert harmony["notes"][0]["start_ticks"] == 24
            assert harmony["notes"][0]["lyric"] == "行"
            assert harmony["notes"][0]["id"] != mandarin_note.id
            clip_ids = {clip["id"] for clip in harmony["vocal_clips"]}
            assert harmony["notes"][0]["clip_id"] in clip_ids
            assert saved["tracks"][0]["notes"][0]["pitch"] == 72
            assert saved["tracks"][0]["notes"][0]["start_ticks"] == 0

            # Generation is one undoable/redoable project transaction.
            page.keyboard.press("Control+z")
            page.wait_for_function("() => document.querySelectorAll('.track-card').length === 2", timeout=5000)
            wait_track_count(base, project.id, 2)
            page.keyboard.press("Control+y")
            page.wait_for_function("() => document.querySelectorAll('.track-card').length === 3", timeout=5000)
            saved = wait_track_count(base, project.id, 3)
            harmony = saved["tracks"][1]
            page.locator(".track-card").nth(1).locator(".track-name").click()

            # Click the harmony note and nudge it as a normal editable note.
            page.wait_for_timeout(500)
            box = page.locator(".piano-roll-canvas").bounding_box()
            assert box
            x, y = note_point(24, 76)
            page.mouse.click(x, y)
            page.wait_for_timeout(150)
            assert "1 selected" in page.locator(".selection-count").inner_text()
            page.keyboard.press("ArrowRight")
            deadline = time.time() + 5
            moved_start = None
            while time.time() < deadline:
                current = httpx.get(f"{base}/api/projects/{project.id}", timeout=3, headers=loopback_auth_headers()).json()
                moved_start = current["tracks"][1]["notes"][0]["start_ticks"]
                if moved_start == 144:
                    break
                time.sleep(0.15)
            assert moved_start == 144
            page.screenshot(path=str(ARTIFACTS / "05_harmony_track_created.png"))

            page.reload(wait_until="networkidle")
            page.wait_for_function("() => document.querySelectorAll('.track-card').length === 3", timeout=5000)
            persisted = httpx.get(f"{base}/api/projects/{project.id}", timeout=3, headers=loopback_auth_headers()).json()
            assert persisted["tracks"][1]["notes"][0]["start_ticks"] == 144

            # Chinese UI exposes the same real operations with translated labels.
            page.goto(base + "/?lang=zh-CN", wait_until="networkidle")
            page.wait_for_selector(".track-card", timeout=8000)
            page.locator(".track-card").first.click(button="right")
            assert page.get_by_role("menuitem", name="智能和声…").is_visible()
            page.get_by_role("menuitem", name="智能和声…").click()
            zh_dialog = page.locator('[data-testid="harmony-dialog"]')
            zh_dialog.wait_for(timeout=5000)
            zh_text = zh_dialog.inner_text()
            assert "生成智能和声" in zh_text and "上方三度" in zh_text and "备用调性" in zh_text and "声部延迟 12 刻" in zh_text
            page.screenshot(path=str(ARTIFACTS / "06_harmony_dialog_zh.png"))
            page.locator('button[aria-label="关闭智能和声弹窗"]').click()
            zh_box = page.locator(".piano-roll-canvas").bounding_box()
            assert zh_box
            box = zh_box
            x, y = note_point(0, 72)
            page.mouse.click(x, y, button="right")
            page.locator(".piano-context-menu button", has_text="音素").click()
            page.wait_for_selector('[data-testid="pronunciation-candidates"] .pronunciation-candidate', timeout=6000)
            zh_panel = page.locator('[data-testid="pronunciation-candidates"]').inner_text()
            assert "字典发音直选" in zh_panel and "无" in zh_panel and "token" in zh_panel.lower()
            assert page.locator(".phoneme-actions button", has_text="恢复自动音素").is_visible()
            panel_geometry = page.evaluate("""() => {
              const editor = document.querySelector('.phoneme-editor')
              const actions = document.querySelector('.phoneme-actions')
              const wrap = document.querySelector('.piano-roll-wrap')
              const editorBox = editor.getBoundingClientRect()
              const actionBox = actions.getBoundingClientRect()
              const wrapBox = wrap.getBoundingClientRect()
              return { editorBottom: editorBox.bottom, actionsBottom: actionBox.bottom, wrapBottom: wrapBox.bottom }
            }""")
            assert panel_geometry["actionsBottom"] <= panel_geometry["editorBottom"]
            assert panel_geometry["editorBottom"] <= panel_geometry["wrapBottom"] + 0.5
            page.screenshot(path=str(ARTIFACTS / "07_pronunciation_panel_zh.png"))

            results.update({
                "mandarin_note": mandarin_note.id,
                "cantonese_note": cantonese_note.id,
                "harmony_track": harmony["id"],
                "harmony_start_after_edit": persisted["tracks"][1]["notes"][0]["start_ticks"],
            })
            results["console_errors"] = [error for error in errors if "/api/events" not in error and "favicon" not in error]
            assert results["console_errors"] == []
            browser.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=5)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait(timeout=5)
    (ARTIFACTS / "results.json").write_text(json.dumps(results, indent=2, ensure_ascii=False))
