import os
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from bdf_studio.core.models import Note, PitchPoint, Project, Track
from bdf_studio.core.phonemes import ensure_note_phonemes
from bdf_studio.core.project_store import ProjectStore
from tests.browser_utils import default_browser_executable, loopback_auth_headers

ROOT = Path(__file__).resolve().parent.parent
ARTIFACTS = ROOT / "artifacts/e2e_screenshots/vocal_doubles_qa"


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
def test_vocal_doubles_panel_creates_editable_humanized_tracks(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    data = tmp_path / "data"
    project = Project(title="Vocal Doubles QA")
    track = project.add_track(Track(name="Lead", language="en"))
    first = track.add_note(Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="hi", pitch_curve=[PitchPoint(offset_ms=120, cents=18)]))
    track.add_note(Note(start_ticks=480, duration_ticks=480, pitch=62, lyric="you"))
    for note in track.notes:
        ensure_note_phonemes(note, "en", project.tick_duration_seconds(note.start_ticks, note.duration_ticks) * 1000.0)
    store = ProjectStore(data / "projects")
    store.save(project)

    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(data)
    env["BDF_STUDIO_PORT"] = "8804"
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = "http://127.0.0.1:8804"
    try:
        wait_health(base)
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            page = browser.new_page(viewport={"width": 1400, "height": 900}, locale="en-US")
            errors = []
            page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
            page.goto(base, wait_until="networkidle")
            page.wait_for_selector(".track-card")

            page.locator(".track-card").first.click(button="right")
            page.get_by_role("menuitem", name="Create vocal doubles").click()
            page.wait_for_selector(".doubles-dialog")
            assert "Creates editable humanized vocal tracks with deterministic ±50% / ±75% stereo pan placement." in page.locator(".doubles-dialog").inner_text()
            page.locator('input[aria-label="Double track count"]').fill("2")
            page.locator('input[aria-label="Doubles similarity"]').evaluate("""el => {
              const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set
              setter.call(el, '85')
              el.dispatchEvent(new Event('input', { bubbles: true }))
            }""")
            assert "Similarity 85.0%" in page.locator(".doubles-dialog").inner_text()
            page.locator(".doubles-dialog input[type=checkbox]").check()
            ARTIFACTS.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(ARTIFACTS / "01_doubles_dialog.png"))
            page.get_by_role("button", name="Create doubles").click()
            page.wait_for_selector(".doubles-dialog", state="detached", timeout=5000)
            page.wait_for_function("() => document.querySelectorAll('.track-card').length === 3", timeout=5000)

            deadline = time.time() + 5
            saved = None
            while time.time() < deadline:
                saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
                if len(saved["tracks"]) == 3:
                    break
                time.sleep(0.15)
            assert saved and len(saved["tracks"]) == 3
            doubles = saved["tracks"][1:3]
            assert [item["pan"] for item in doubles] == [-0.5, 0.5]
            assert all(item["type"] == "vocal" and len(item["notes"]) == 2 for item in doubles)
            assert all(not item["clips"] and not item["render_path"] for item in doubles)
            assert all(note["id"] != first.id for note in doubles[0]["notes"])
            assert any(
                (copy["start_ticks"], copy["duration_ticks"]) != (source["start_ticks"], source["duration_ticks"])
                for double in doubles
                for copy, source in zip(double["notes"], saved["tracks"][0]["notes"], strict=False)
            )
            assert doubles[0]["notes"][0]["pitch_curve"][0]["cents"] != 18
            for double in doubles:
                ordered = sorted(double["notes"], key=lambda note: note["start_ticks"])
                for left, right in zip(ordered, ordered[1:], strict=False):
                    assert right["start_ticks"] >= left["start_ticks"] + left["duration_ticks"]
                for note in ordered:
                    vowels = [phoneme for phoneme in note["phonemes"] if phoneme["is_vowel"]]
                    assert vowels and abs(vowels[0]["start_ms"]) <= 0.75
                    first_vowel_index = next(index for index, phoneme in enumerate(note["phonemes"]) if phoneme["is_vowel"])
                    body_total = sum(phoneme["duration_ms"] for phoneme in note["phonemes"][first_vowel_index:])
                    expected_ms = project.tick_duration_seconds(note["start_ticks"], note["duration_ticks"]) * 1000.0
                    assert abs(body_total - expected_ms) < 0.1

            page.keyboard.press("Control+z")
            page.wait_for_function("() => document.querySelectorAll('.track-card').length === 1", timeout=5000)
            deadline = time.time() + 5
            while time.time() < deadline:
                if len(httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()["tracks"]) == 1:
                    break
                time.sleep(0.15)
            assert len(httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()["tracks"]) == 1
            page.keyboard.press("Control+y")
            page.wait_for_function("() => document.querySelectorAll('.track-card').length === 3", timeout=5000)
            deadline = time.time() + 5
            while time.time() < deadline:
                if len(httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()["tracks"]) == 3:
                    break
                time.sleep(0.15)
            assert len(httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()["tracks"]) == 3
            page.reload(wait_until="networkidle")
            page.wait_for_function("() => document.querySelectorAll('.track-card').length === 3", timeout=5000)
            names = page.evaluate("() => Array.from(document.querySelectorAll('.track-name')).map(input => input.value)")
            assert any("double 1" in name for name in names)
            page.screenshot(path=str(ARTIFACTS / "02_doubles_created.png"))
            assert errors == []
            browser.close()
    finally:
        server.kill()
        server.wait(timeout=5)
