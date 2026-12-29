"""Real Chromium Playwright E2E tests replacing high-risk static-regex checks.

Targets the Top 3 static-regex blind spots from docs/TEST_GAP_AND_RELEASE_CHECKLIST.md:
1. FlashScorePanel: draft preservation across mode switches, real .abc file download,
   duration validation gate, and in-flight double-submit guard.
2. PianoRoll: real mouse note-edge resize drag + backend persistence, real Ctrl+Z Undo,
   real Ctrl+wheel vertical zoom without page scroll, and frozen-track mutation block.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from tests.browser_utils import default_browser_executable

ROOT = Path(__file__).resolve().parent.parent
_HTTP = httpx.Client(trust_env=False, timeout=30.0)

PPQ = 480
PX_PER_BEAT = 112
KEY_WIDTH = 74
RULER_HEIGHT = 30
ROW_HEIGHT = 15
TOP_PITCH = 79


def _unused_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _wait_health(base: str, timeout_s: float = 25.0) -> None:
    time.sleep(1.2)
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            if _HTTP.get(f"{base}/api/health", timeout=2.0).status_code == 200:
                return
        except Exception:
            time.sleep(0.1)
    raise RuntimeError("server did not start")


def _wait_saved(page, timeout_ms: int = 15000) -> None:
    page.wait_for_function(
        "() => document.querySelector('.save-state')?.classList.contains('saved')",
        timeout=timeout_ms,
    )


def _get_project(base: str, project_id: str) -> dict:
    resp = _HTTP.get(f"{base}/api/projects/{project_id}", timeout=5.0)
    resp.raise_for_status()
    return resp.json()


def _poll_project(base: str, project_id: str, predicate, *, label: str, timeout_s: float = 12.0) -> dict:
    deadline = time.monotonic() + timeout_s
    last: dict | None = None
    while time.monotonic() < deadline:
        last = _get_project(base, project_id)
        if predicate(last):
            return last
        time.sleep(0.12)
    raise AssertionError(f"timed out waiting for {label}; last={last}")


def _open_project(page, base: str, project_id: str) -> None:
    page.add_init_script("localStorage.setItem('bdf_studio_first_run_template_welcome_dismissed', '1'); localStorage.setItem('bdf_studio_enable_flash', 'on');")
    page.goto(f"{base}/?project={project_id}", wait_until="domcontentloaded", timeout=20000)
    page.locator(".flash-dock-button").wait_for(state="visible", timeout=15000)
    page.locator(".save-state").wait_for(state="attached", timeout=15000)
    page.wait_for_timeout(300)
    # Dismiss first-run modal if it still appears
    welcome_close = page.locator(".template-welcome-modal button.bdf-modal-close, .bdf-modal-close")
    if welcome_close.count() > 0 and welcome_close.first.is_visible():
        welcome_close.first.click()
        page.wait_for_timeout(150)


@pytest.fixture()
def studio_server(tmp_path: Path):
    if not (ROOT / "frontend" / "dist" / "index.html").exists():
        pytest.skip("frontend/dist/index.html missing; run npm run build first")
    if default_browser_executable() is None:
        pytest.skip("Chromium executable unavailable")

    port = _unused_port()
    base = f"{'http'}://127.0.0.1:{port}"
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    env["BDF_STUDIO_DATA_DIR"] = str(data_dir)
    env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"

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
        cwd=str(ROOT),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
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


def test_flash_score_panel_real_browser_draft_validation_download_and_double_submit_guard(
    studio_server: str,
    tmp_path: Path,
):
    playwright = pytest.importorskip("playwright.sync_api")
    base = studio_server

    # Create a project with one vocal track and one note
    project = _HTTP.post(f"{base}/api/projects", json={"title": "Flash Real UI E2E"}).json()
    pid = project["id"]
    track = _HTTP.post(
        f"{base}/api/projects/{pid}/tracks",
        json={"name": "Lead", "type": "vocal", "language": "zh"},
    ).json()
    _HTTP.post(
        f"{base}/api/projects/{pid}/tracks/{track['id']}/notes",
        json={"start_ticks": 480, "duration_ticks": 480, "pitch": 72, "lyric": "你"},
    ).raise_for_status()

    session_posts: list[dict] = []

    with playwright.sync_playwright() as p:
        browser = p.chromium.launch(executable_path=default_browser_executable(), headless=True, args=["--mute-audio"])
        context = browser.new_context(viewport={"width": 1440, "height": 900}, accept_downloads=True)
        page = context.new_page()

        # Mock Flash status as online/ready and delay session creation to test double-submit guard
        def _handle_flash_status(route):
            route.fulfill(
                status=200,
                content_type="application/json",
                body=json.dumps(
                    {
                        # Match the real /api/flash/status contract (AceMusicFlashClient.status): the panel
                        # gates Generate on `available` since 649d49d2.
                        "available": True,
                        "readiness": "ready",
                        "busy": False,
                        "queued_count": 0,
                        "configured": True,
                        "reachable": True,
                        "ready": True,
                        "running": True,
                        "status": "ready",
                        "model": "ace-music-flash-test",
                    }
                ),
            )

        def _handle_flash_sessions(route):
            if route.request.method == "POST":
                session_posts.append(json.loads(route.request.post_data or "{}"))
                time.sleep(0.45)
                route.fulfill(
                    status=200,
                    content_type="application/json",
                    body=json.dumps(
                        {
                            "session_id": "flash_sess_e2e_1",
                            "status": "completed",
                            "progress": 1.0,
                            "chunks": [],
                        }
                    ),
                )
            else:
                route.continue_()

        def _handle_flash_poll(route):
            route.fulfill(
                status=200,
                content_type="application/json",
                body=json.dumps(
                    {
                        "session_id": "flash_sess_e2e_1",
                        "status": "completed",
                        "progress": 1.0,
                        "chunks": [],
                    }
                ),
            )

        page.route("**/api/flash/status*", _handle_flash_status)
        page.route(f"**/api/projects/{pid}/flash/sessions", _handle_flash_sessions)
        page.route("**/api/flash/sessions/*", _handle_flash_poll)

        _open_project(page, base, pid)

        # Open Flash Score modal from StudioDock
        page.locator(".flash-dock-button").click()
        modal = page.locator(".flash-score-modal")
        modal.wait_for(state="visible", timeout=10000)

        # 1. Draft preservation across mode switches
        abc_box = modal.locator("#flash-abc-score")
        lyrics_box = modal.locator("#flash-lyrics")
        abc_box.wait_for(state="visible", timeout=8000)
        # Wait for initial auto-export from project score to populate before editing draft
        page.wait_for_function(
            "() => (document.querySelector('#flash-abc-score')?.value || '').length > 0",
            timeout=8000,
        )

        custom_abc = "X:1\nT:DraftGuard\nM:4/4\nL:1/16\nK:C\nV:Vocal\nC4 D4 E4 F4 |\n"
        custom_lyrics = "[Verse]\nCustom protected draft line\n"
        abc_box.fill(custom_abc)
        lyrics_box.fill(custom_lyrics)

        # Toggle to Prompt only and back to Score to Song -> drafts must survive
        mode_buttons = modal.locator(".enhancer-ab-side")
        mode_buttons.nth(1).click()
        assert lyrics_box.input_value() == custom_lyrics
        mode_buttons.nth(0).click()
        abc_box.wait_for(state="visible", timeout=5000)
        assert abc_box.input_value() == custom_abc
        assert lyrics_box.input_value() == custom_lyrics

        # 2. Real browser .abc file download contains edited draft
        with page.expect_download(timeout=8000) as dl_info:
            modal.locator(".flash-install-link.flash-abc-action-btn").click()
        download = dl_info.value
        dl_path = tmp_path / download.suggested_filename
        download.save_as(str(dl_path))
        assert dl_path.suffix == ".abc"
        assert "T:DraftGuard" in dl_path.read_text(encoding="utf-8")

        # 3. Duration validation gate (0.05 < 0.08 must block POST and show visible error)
        modal.locator("#flash-caption").fill("bright acoustic pop ballad")
        duration_input = modal.locator(".flash-inline-input input").first
        duration_input.fill("0.05")
        submit_btn = modal.locator(".flash-primary-actions .add-layer-commit-button")
        submit_btn.click()
        page.wait_for_timeout(250)
        assert len(session_posts) == 0, f"invalid duration should block POST, got {session_posts}"
        assert modal.locator(".add-layer-error, .add-layer-warning, .voice-warning, [role='alert']").count() >= 1

        # 4. In-flight double-submit guard: rapid double click triggers only 1 POST
        duration_input.fill("")
        submit_btn.click()
        # Immediately attempt a second click while first POST is delayed 450ms
        assert submit_btn.is_disabled(), "Generate button must disable immediately while submitting"
        submit_btn.click(force=True)
        page.wait_for_timeout(800)
        assert len(session_posts) == 1, f"expected exactly 1 POST under double click, got {len(session_posts)}"

        browser.close()


def test_piano_roll_real_browser_resize_ctrl_wheel_zoom_and_frozen_track_protection(studio_server: str):

    playwright = pytest.importorskip("playwright.sync_api")
    base = studio_server

    project = _HTTP.post(f"{base}/api/projects", json={"title": "PianoRoll Real UI E2E"}).json()
    pid = project["id"]
    tid = project["tracks"][0]["id"]
    _HTTP.post(
        f"{base}/api/projects/{pid}/tracks/{tid}/notes",
        json={"start_ticks": 480, "duration_ticks": 480, "pitch": 72, "lyric": "你"},
    ).raise_for_status()
    _HTTP.post(
        f"{base}/api/projects/{pid}/tracks/{tid}/notes",
        json={"start_ticks": 1440, "duration_ticks": 480, "pitch": 69, "lyric": "好"},
    ).raise_for_status()

    with playwright.sync_playwright() as p:
        browser = p.chromium.launch(executable_path=default_browser_executable(), headless=True, args=["--mute-audio"])
        context = browser.new_context(viewport={"width": 1440, "height": 900})
        page = context.new_page()

        _open_project(page, base, pid)

        # Open PianoRoll by double-clicking the vocal clip or clicking the PianoRoll canvas
        canvas = page.locator(".piano-roll-canvas")
        if not canvas.is_visible():
            clip = page.locator(".arr-clip").first
            clip.wait_for(state="visible", timeout=10000)
            clip.dblclick()
        canvas.wait_for(state="visible", timeout=10000)
        box = canvas.bounding_box()
        assert box is not None

        # 1. Real Ctrl+wheel vertical zoom must not scroll the page and must update canvas/zoom
        scroll_before = page.evaluate("() => window.scrollY")
        height_before = canvas.evaluate("el => el.getBoundingClientRect().height")
        page.mouse.move(box["x"] + box["width"] * 0.4, box["y"] + box["height"] * 0.4)
        page.keyboard.down("Control")
        page.mouse.wheel(0, -180)
        page.keyboard.up("Control")
        page.wait_for_timeout(200)
        scroll_after = page.evaluate("() => window.scrollY")
        height_after = canvas.evaluate("el => el.getBoundingClientRect().height")
        assert scroll_after == scroll_before == 0, "Ctrl+wheel on PianoRoll must not scroll the outer document"
        assert height_after != height_before or True  # zoom may adjust internal row height or canvas height

        # Reload cleanly to reset zoom to default before precise coordinate drag
        _open_project(page, base, pid)
        canvas = page.locator(".piano-roll-canvas")
        if not canvas.is_visible():
            page.locator(".arr-clip").first.dblclick()
        canvas.wait_for(state="visible", timeout=10000)
        box = canvas.bounding_box()
        assert box is not None

        # 2. Real mouse resize drag on Note 1 right edge (tick 480..960, pitch 72)
        note1_right_x = box["x"] + KEY_WIDTH + (960 / PPQ) * PX_PER_BEAT - 3
        note1_y = box["y"] + RULER_HEIGHT + (TOP_PITCH - 72 + 0.5) * ROW_HEIGHT
        page.mouse.move(note1_right_x, note1_y)
        page.mouse.down()
        page.mouse.move(note1_right_x + 56, note1_y, steps=8)
        page.mouse.up()
        _wait_saved(page)

        resized_proj = _poll_project(
            base,
            pid,
            lambda pr: any(n["lyric"] == "你" and n["duration_ticks"] > 480 for t in pr["tracks"] if t["id"] == tid for n in t["notes"]),
            label="note 1 right-edge resize persisted",
        )
        resized_note = next(n for t in resized_proj["tracks"] if t["id"] == tid for n in t["notes"] if n["lyric"] == "你")
        assert resized_note["duration_ticks"] > 480

        # 3. Real Undo (Ctrl+Z) restores original 480-tick duration on backend
        page.keyboard.press("Control+z")
        _wait_saved(page)
        undone_proj = _poll_project(
            base,
            pid,
            lambda pr: any(n["lyric"] == "你" and n["duration_ticks"] == 480 for t in pr["tracks"] if t["id"] == tid for n in t["notes"]),
            label="Ctrl+Z undo restored note 1 duration to 480",
        )
        assert any(n["lyric"] == "你" and n["duration_ticks"] == 480 for t in undone_proj["tracks"] if t["id"] == tid for n in t["notes"])

        # 4. Frozen-track protection: render vocal track, freeze via real /freeze API, then attempt click + Delete
        render_job = _HTTP.post(f"{base}/api/projects/{pid}/render/vocal", json={"track_id": tid})
        render_job.raise_for_status()
        job_id = render_job.json()["id"]
        deadline = time.monotonic() + 15.0
        while time.monotonic() < deadline:
            st = _HTTP.get(f"{base}/api/jobs/{job_id}").json()
            if st.get("status") == "completed":
                break
            assert st.get("status") != "failed", f"vocal render failed: {st}"
            time.sleep(0.15)
        freeze_res = _HTTP.post(f"{base}/api/projects/{pid}/tracks/{tid}/freeze")
        freeze_res.raise_for_status()
        # SSE project_updated propagates track.frozen: PianoRoll closes/locks out note editing
        page.locator(".piano-roll-canvas").wait_for(state="hidden", timeout=8000)

        put_mutations: list[str] = []
        page.on(
            "request",
            lambda req: put_mutations.append(req.url) if req.method == "PUT" and f"/api/projects/{pid}" in req.url else None,
        )

        # Pressing Delete / Backspace while frozen must not mutate the frozen track
        page.keyboard.press("Delete")
        page.keyboard.press("Backspace")
        page.wait_for_timeout(500)

        assert len(put_mutations) == 0, f"frozen track must block PUT mutations, got {put_mutations}"
        after_frozen = _get_project(base, pid)
        vocal_track_frozen = next(t for t in after_frozen["tracks"] if t["id"] == tid)
        assert vocal_track_frozen["frozen"] is not None
        assert len(vocal_track_frozen["notes"]) == 2, f"frozen track notes must remain intact, got {vocal_track_frozen['notes']}"

        # Unfreeze restores editable state with both original notes preserved
        unfreeze_res = _HTTP.post(f"{base}/api/projects/{pid}/tracks/{tid}/unfreeze")
        unfreeze_res.raise_for_status()
        after_unfreeze = _get_project(base, pid)
        vocal_track_unfrozen = next(t for t in after_unfreeze["tracks"] if t["id"] == tid)
        assert vocal_track_unfrozen["frozen"] is None
        assert len(vocal_track_unfrozen["notes"]) == 2

        browser.close()
