"""Golden chaos and destructive-boundary end-to-end coverage.

These tests exercise the real backend (isolated via a temporary
BDF_STUDIO_DATA_DIR) and the real production frontend build through
Playwright. They intentionally avoid source-text assertions and never touch
the repository working tree: every server workspace, exported download, and
server log lives under pytest's tmp_path.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
import socket
import subprocess
import sys
import time
import wave
from contextlib import contextmanager
from pathlib import Path

import httpx
import pytest

from bdf_studio.core.models import (
    MidiClip,
    MidiNote,
    Note,
    Project,
    Track,
    TrackType,
)
from bdf_studio.core.project_store import ProjectStore
from tests.browser_utils import default_browser_executable, open_studio_tab

ROOT = Path(__file__).resolve().parent.parent
FRONTEND_BUNDLE = ROOT / "frontend" / "dist" / "index.html"

# Loopback requests must never go through a user/system HTTP proxy.
_HTTP = httpx.Client(trust_env=False, timeout=30.0)


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _sha256_bytes(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def _sha256_file(path: Path) -> str:
    return _sha256_bytes(path.read_bytes())


def _tail(path: Path, limit: int = 2500) -> str:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    return text[-limit:]


def _wait_health(base: str, proc: subprocess.Popen, log_path: Path, timeout: float = 30.0) -> None:
    # Give uvicorn time to finish binding/startup before the first probe; an
    # immediate connect on Windows can abort the accept loop (WinError 64).
    time.sleep(1.5)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(
                f"test server exited early with code {proc.returncode}: {_tail(log_path)}"
            )
        try:
            response = _HTTP.get(f"{base}/api/health", timeout=2.0)
            if response.status_code == 200:
                return
        except httpx.HTTPError:
            pass
        time.sleep(0.1)
    raise RuntimeError(f"test server did not become healthy within {timeout}s: {_tail(log_path)}")


@contextmanager
def running_server(
    tmp_path: Path,
    *,
    fixture: bool = True,
    fixture_delay: float | None = None,
    extra_env: dict[str, str | None] | None = None,
):
    data = tmp_path / "data"
    data.mkdir(parents=True, exist_ok=True)
    port = _free_port()
    base = f"http://127.0.0.1:{port}"
    env = os.environ.copy()
    env.pop("BDF_STUDIO_CI_SYNTH_FIXTURE", None)
    env.pop("BDF_STUDIO_CI_FIXTURE_DELAY_SECONDS", None)
    env["BDF_STUDIO_DATA_DIR"] = str(data)
    env["BDF_STUDIO_PORT"] = str(port)
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    if fixture:
        env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
    if fixture_delay is not None:
        env["BDF_STUDIO_CI_FIXTURE_DELAY_SECONDS"] = str(fixture_delay)
    for key, value in (extra_env or {}).items():
        if value is None:
            env.pop(key, None)
        else:
            env[key] = str(value)
    log_path = tmp_path / f"server_{port}.log"
    log_file = log_path.open("wb")
    proc = subprocess.Popen(
        [sys.executable, "-m", "bdf_studio.server.app"],
        cwd=ROOT,
        env=env,
        stdout=log_file,
        stderr=subprocess.STDOUT,
    )
    try:
        _wait_health(base, proc, log_path, timeout=30.0)
        yield base, data
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
        log_file.close()


def _require_browser():
    if not FRONTEND_BUNDLE.exists():
        pytest.skip("frontend production build (frontend/dist/index.html) is required")
    playwright = pytest.importorskip(
        "playwright.sync_api", reason="Playwright Python package is required for browser E2E"
    )
    chrome = Path(
        (os.environ.get("BDF_STUDIO_CHROME") or "").strip() or default_browser_executable()
    )
    if not chrome.exists():
        pytest.skip(f"system Chrome/Edge browser is not available at {chrome}")
    return playwright, chrome


@contextmanager
def browser_session(playwright, chrome: Path, *, locale: str = "en-US"):
    with playwright.sync_playwright() as p:
        browser = p.chromium.launch(
            headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"]
        )
        context = browser.new_context(viewport={"width": 1400, "height": 900}, locale=locale)
        page = context.new_page()
        try:
            yield page
        finally:
            context.close()
            browser.close()


def _attach_trackers(page):
    console_errors: list[str] = []
    page_errors: list[str] = []
    server_errors: list[tuple[int, str]] = []
    page.on(
        "console",
        lambda message: console_errors.append(message.text) if message.type == "error" else None,
    )
    page.on("pageerror", lambda error: page_errors.append(str(error)))
    page.on(
        "response",
        lambda response: server_errors.append((response.status, response.url))
        if response.status >= 500
        else None,
    )
    return console_errors, page_errors, server_errors


def _unexpected_console_errors(errors: list[str], *, allow: tuple[str, ...] = ()) -> list[str]:
    unexpected = []
    for text in errors:
        if "/api/events" in text or "favicon" in text:
            continue
        if any(token in text for token in allow):
            continue
        unexpected.append(text)
    return unexpected


def _dismiss_welcome_if_present(page) -> None:
    close = page.locator(".first-run-welcome-close")
    if close.count() and close.first.is_visible():
        close.first.click()
        page.wait_for_selector(".first-run-welcome", state="detached", timeout=5000)


def _open_app(page, base: str, query: str, *, dismiss_welcome: bool = True) -> None:
    page.goto(f"{base}/?qa={query}", wait_until="networkidle")
    if dismiss_welcome:
        _dismiss_welcome_if_present(page)
    page.wait_for_selector(".title-input", timeout=10000)
    page.wait_for_selector(".arrangement-view canvas", timeout=10000)


def _wait_job(base: str, job_id: str, *, timeout: float = 10.0) -> dict:
    deadline = time.monotonic() + timeout
    last: dict | None = None
    while time.monotonic() < deadline:
        last = _HTTP.get(f"{base}/api/jobs/{job_id}", timeout=3.0).json()
        if last["status"] in {"completed", "failed", "canceled"}:
            return last
        time.sleep(0.05)
    raise AssertionError(f"job {job_id} did not reach a terminal state within {timeout}s: {last!r}")


def _wait_until(probe, predicate, *, timeout: float, description: str):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        try:
            last = probe()
            if predicate(last):
                return last
        except Exception as exc:  # pragma: no cover - diagnostic capture on timeout only
            last = exc
        time.sleep(0.08)
    raise AssertionError(f"timed out waiting for {description}; last={last!r}")


def test_empty_project_render_disabled_and_export_boundaries_e2e(tmp_path):
    playwright, chrome = _require_browser()
    with running_server(tmp_path, fixture=True) as (base, data):
        project = _HTTP.post(
            f"{base}/api/projects", json={"title": "Empty Edge Project"}, timeout=10
        ).json()
        project_id = project["id"]
        track_id = project["tracks"][0]["id"]
        assert project["tracks"][0]["type"] == "vocal"
        assert project["tracks"][0]["notes"] == []

        with browser_session(playwright, chrome) as page:
            console_errors, page_errors, server_errors = _attach_trackers(page)
            _open_app(page, base, "golden-chaos-empty")
            assert page.locator(".title-input").input_value() == "Empty Edge Project"

            open_studio_tab(page, "voice")
            render_button = page.locator(".render-button").first
            render_button.wait_for(state="visible", timeout=6000)
            assert "Render vocal" in render_button.inner_text()
            assert render_button.is_disabled(), "empty vocal track render button must be disabled"

            jobs_before = _HTTP.get(f"{base}/api/jobs", timeout=5).json()
            assert jobs_before == []
            page.evaluate(
                """() => {
                  const button = document.querySelector('.render-button')
                  if (button) button.click()
                }"""
            )
            page.wait_for_timeout(350)
            jobs_after = _HTTP.get(f"{base}/api/jobs", timeout=5).json()
            assert jobs_after == [], f"clicking disabled empty-project render created jobs: {jobs_after}"

            open_studio_tab(page, "export")
            page.wait_for_selector("#inspector-export", timeout=5000)

            wav_link = page.locator("#inspector-export a.export-button", has_text="WAV").first
            with page.expect_response(
                lambda response: "/export/wav" in response.url
                and response.request.method == "GET",
                timeout=8000,
            ) as wav_response_info:
                wav_link.click()
            wav_response = wav_response_info.value
            assert wav_response.status == 422
            wav_detail = wav_response.json()["detail"]
            assert "project contains no audible or rendered audio frames to export" in wav_detail
            page.wait_for_timeout(200)
            assert wav_detail in page.locator("body").inner_text()

            # The rejected WAV navigation replaced the app document; reopen it before ABC.
            _open_app(page, base, "golden-chaos-empty")
            open_studio_tab(page, "export")
            page.wait_for_selector("#inspector-export", timeout=5000)
            abc_link = page.locator("#inspector-export a.export-button", has_text="ABC").first
            with page.expect_response(
                lambda response: "/export/abc" in response.url
                and response.request.method == "GET",
                timeout=8000,
            ) as response_info:
                abc_link.click()
            abc_response = response_info.value
            assert abc_response.status == 422
            abc_detail = abc_response.json()["detail"]
            assert "project has no vocal notes, chords, or instrument notes" in abc_detail
            page.wait_for_timeout(200)
            assert abc_detail in page.locator("body").inner_text()

            assert page_errors == []
            assert server_errors == []
            assert _unexpected_console_errors(
                console_errors, allow=("status of 422", "/export/abc", "status of 404")
            ) == []

        project_file = data / "projects" / f"{project_id}.bdfproj"
        baseline_bytes = project_file.read_bytes()
        baseline_hash = _sha256_bytes(baseline_bytes)

        render_response = _HTTP.post(
            f"{base}/api/projects/{project_id}/render/vocal",
            json={"track_id": track_id},
            timeout=10,
        )
        assert render_response.status_code == 200, render_response.text
        job = _wait_job(base, render_response.json()["id"], timeout=10.0)
        assert job["status"] == "failed"
        assert "at least one note in an active vocal clip" in (job.get("error") or "")
        assert job.get("output_path") in (None, "")
        assert project_file.read_bytes() == baseline_bytes
        assert _sha256_file(project_file) == baseline_hash

        saved = _HTTP.get(f"{base}/api/projects/{project_id}", timeout=5).json()
        assert saved["tracks"][0].get("render_path") in (None, "")

        abc = _HTTP.get(f"{base}/api/projects/{project_id}/export/abc", timeout=10)
        assert abc.status_code == 422
        assert "project has no vocal notes, chords, or instrument notes" in abc.json()["detail"]

        stems = _HTTP.get(f"{base}/api/projects/{project_id}/export/stems", timeout=10)
        assert stems.status_code == 422
        assert "no audible track audio available for stem export" in stems.json()["detail"]

        wav = _HTTP.get(f"{base}/api/projects/{project_id}/export/wav", timeout=10)
        assert wav.status_code == 422
        assert "project contains no audible or rendered audio frames to export" in wav.json()["detail"]

        midi = _HTTP.get(f"{base}/api/projects/{project_id}/export/mid", timeout=10)
        assert midi.status_code == 200
        assert midi.content.startswith(b"MThd")

        lrc = _HTTP.get(f"{base}/api/projects/{project_id}/export/lrc", timeout=10)
        assert lrc.status_code == 200

        unsupported = _HTTP.get(f"{base}/api/projects/{project_id}/export/not-a-format", timeout=10)
        assert unsupported.status_code == 400
        assert "unsupported export format" in unsupported.json()["detail"]

        assert project_file.read_bytes() == baseline_bytes
        assert _sha256_file(project_file) == baseline_hash


def test_no_voicebank_render_reports_explicit_error_without_hang_e2e(tmp_path):
    playwright, chrome = _require_browser()
    missing_root = tmp_path / "missing_voice_libraries"
    extra_env = {
        "BDF_STUDIO_SOULX_REPO": str(missing_root / "SoulX-Singer"),
        "BDF_STUDIO_DIFFSINGER_DIR": str(missing_root / "voicebanks"),
        "BDF_STUDIO_DIFFSINGER_VOCODER_DIR": str(missing_root / "vocoders"),
        "BDF_STUDIO_FLUIDSYNTH_SF2": str(missing_root / "missing.sf2"),
    }
    with running_server(tmp_path, fixture=False, extra_env=extra_env) as (base, data):
        diagnostics = _HTTP.get(f"{base}/api/system/diagnostics", timeout=10).json()
        assert diagnostics["fixture_mode"] is False
        assert diagnostics["diffsinger"]["ready"] is False
        assert diagnostics["diffsinger"]["voicebanks_count"] == 0
        assert diagnostics["diffsinger"]["vocoders_count"] == 0

        project = _HTTP.post(
            f"{base}/api/projects", json={"title": "No Library Edge Project"}, timeout=10
        ).json()
        project_id = project["id"]
        track_id = project["tracks"][0]["id"]
        note_response = _HTTP.post(
            f"{base}/api/projects/{project_id}/tracks/{track_id}/notes",
            json={
                "start_ticks": 0,
                "duration_ticks": 480,
                "pitch": 60,
                "lyric": "你",
                "velocity": 90,
            },
            timeout=10,
        )
        assert note_response.status_code == 200, note_response.text

        project_file = data / "projects" / f"{project_id}.bdfproj"
        baseline_bytes = project_file.read_bytes()
        baseline_hash = _sha256_bytes(baseline_bytes)

        started = time.monotonic()
        api_render = _HTTP.post(
            f"{base}/api/projects/{project_id}/render/vocal",
            json={"track_id": track_id},
            timeout=20,
        )
        assert time.monotonic() - started < 15.0
        assert api_render.status_code in {200, 422}, api_render.text
        assert api_render.status_code != 500
        error_cues = (
            "soulx-singer source is missing",
            "no diffsinger voicebank",
            "voicebank",
            "not installed",
            "bootstrap_models",
        )
        if api_render.status_code == 200:
            api_job = _wait_job(base, api_render.json()["id"], timeout=15.0)
            assert api_job["status"] == "failed", api_job
            api_error = str(api_job.get("error") or api_job.get("message") or "")
            assert any(cue in api_error.lower() for cue in error_cues), api_error
            assert len(api_error) > 20
        else:
            api_detail = str(api_render.json().get("detail") or api_render.text)
            assert any(cue in api_detail.lower() for cue in error_cues), api_detail
        assert project_file.read_bytes() == baseline_bytes
        assert _sha256_file(project_file) == baseline_hash

        with browser_session(playwright, chrome) as page:
            console_errors, page_errors, server_errors = _attach_trackers(page)
            _open_app(page, base, "golden-chaos-no-voicebank")
            assert page.locator(".title-input").input_value() == "No Library Edge Project"

            open_studio_tab(page, "voice")
            render_button = page.locator(".render-button").first
            render_button.wait_for(state="visible", timeout=6000)
            assert "Render vocal" in render_button.inner_text()
            assert render_button.is_enabled(), "track with a lyric note must allow clicking render"

            click_started = time.monotonic()
            render_button.click()
            alert = page.locator(".bdf-render-alert")
            alert.wait_for(state="visible", timeout=25000)
            elapsed = time.monotonic() - click_started
            assert elapsed < 25.0, f"no-voicebank render feedback took too long: {elapsed:.2f}s"
            alert_text = alert.inner_text()
            lowered = alert_text.lower()
            assert any(
                phrase in lowered
                for phrase in (
                    "vocal render requires an installed diffsinger voicebank",
                    "ai vocal engine not installed",
                    "soulx-singer source is missing",
                    "no diffsinger voicebank",
                )
            ), f"render alert did not explain the missing voice library: {alert_text!r}"
            assert "traceback" not in lowered

            jobs = _wait_until(
                lambda: _HTTP.get(f"{base}/api/jobs", timeout=5).json(),
                lambda items: all(item["status"] not in {"queued", "running"} for item in items),
                timeout=10.0,
                description="no-voicebank render jobs did not settle",
            )
            assert all(item["status"] not in {"queued", "running"} for item in jobs), jobs
            for item in jobs:
                if item["project_id"] == project_id:
                    assert item["status"] == "failed", item
                    text = str(item.get("error") or item.get("message") or "")
                    assert any(cue in text.lower() for cue in error_cues), text

            saved = _HTTP.get(f"{base}/api/projects/{project_id}", timeout=5).json()
            assert saved["tracks"][0].get("render_path") in (None, "")
            assert len(saved["tracks"][0]["notes"]) == 1
            assert project_file.read_bytes() == baseline_bytes
            assert _sha256_file(project_file) == baseline_hash
            assert page_errors == []
            assert server_errors == []
            assert _unexpected_console_errors(console_errors) == []


def test_render_cancellation_mid_flight_via_ui_e2e(tmp_path):
    playwright, chrome = _require_browser()
    with running_server(tmp_path, fixture=True, fixture_delay=8.0) as (base, data):
        project = _HTTP.post(
            f"{base}/api/projects", json={"title": "Cancel Edge Project"}, timeout=10
        ).json()
        project_id = project["id"]
        track_id = project["tracks"][0]["id"]
        note_response = _HTTP.post(
            f"{base}/api/projects/{project_id}/tracks/{track_id}/notes",
            json={
                "start_ticks": 0,
                "duration_ticks": 480,
                "pitch": 60,
                "lyric": "你",
                "velocity": 90,
            },
            timeout=10,
        )
        assert note_response.status_code == 200, note_response.text

        project_file = data / "projects" / f"{project_id}.bdfproj"
        baseline_bytes = project_file.read_bytes()
        baseline_hash = _sha256_bytes(baseline_bytes)

        with browser_session(playwright, chrome) as page:
            console_errors, page_errors, server_errors = _attach_trackers(page)
            _open_app(page, base, "golden-chaos-cancel")
            assert page.locator(".title-input").input_value() == "Cancel Edge Project"

            open_studio_tab(page, "voice")
            render_button = page.locator(".render-button").first
            render_button.wait_for(state="visible", timeout=6000)
            with page.expect_response(
                lambda response: response.url.endswith(
                    f"/api/projects/{project_id}/render/vocal"
                )
                and response.request.method == "POST",
                timeout=15000,
            ) as render_info:
                render_button.click()
            render_response = render_info.value
            assert render_response.status == 200
            job_id = render_response.json()["id"]

            running_job = _wait_until(
                lambda: _HTTP.get(f"{base}/api/jobs/{job_id}", timeout=3.0).json(),
                lambda job: job["status"] == "running",
                timeout=10.0,
                description="render job to enter running state",
            )
            running_seen = time.monotonic()
            page.wait_for_timeout(350)
            still_running = _HTTP.get(f"{base}/api/jobs/{job_id}", timeout=3.0).json()
            assert still_running["status"] == "running", still_running
            assert 0.0 <= float(still_running["progress"]) < 0.95
            assert running_job["id"] == job_id

            open_studio_tab(page, "jobs")
            cancel_button = page.locator(".job-card.running button.job-cancel").first
            cancel_button.wait_for(state="visible", timeout=4000)
            cancel_started = time.monotonic()
            with page.expect_response(
                lambda response: response.url.endswith(f"/api/jobs/{job_id}/cancel")
                and response.request.method == "POST",
                timeout=5000,
            ) as cancel_info:
                cancel_button.click()
            cancel_response = cancel_info.value
            assert cancel_response.status == 200, cancel_response.text()
            cancel_payload = cancel_response.json()
            assert cancel_payload["status"] in {"running", "canceled"}
            assert "cancel" in str(cancel_payload.get("message") or "").lower()

            terminal = _wait_job(base, job_id, timeout=4.0)
            terminal_at = time.monotonic()
            assert terminal["status"] == "canceled", terminal
            assert terminal.get("error") is None, terminal
            assert terminal.get("message") == "cancelled", terminal
            assert terminal_at - cancel_started < 4.0
            assert terminal_at - running_seen < 6.0, (
                "job should be cancelled before the 8s fixture delay completes"
            )
            assert terminal.get("output_path") in (None, "")
            assert terminal.get("diagnostic_path") in (None, "")

            jobs_path = data / "renders" / "jobs.json"
            persisted = _wait_until(
                lambda: json.loads(jobs_path.read_text(encoding="utf-8")),
                lambda items: any(
                    item.get("id") == job_id and item.get("status") == "canceled"
                    for item in items
                ),
                timeout=5.0,
                description="canceled job state persisted to jobs.json",
            )
            persisted_job = next(item for item in persisted if item["id"] == job_id)
            assert persisted_job.get("error") is None
            assert persisted_job.get("message") == "cancelled"

            again = _HTTP.post(f"{base}/api/jobs/{job_id}/cancel", timeout=5)
            assert again.status_code == 409
            assert "cannot cancel render job" in again.json()["detail"]
            missing = _HTTP.post(f"{base}/api/jobs/job_missing_cancel/cancel", timeout=5)
            assert missing.status_code == 404
            assert "render job not found" in missing.json()["detail"]

            saved = _HTTP.get(f"{base}/api/projects/{project_id}", timeout=5).json()
            assert saved["tracks"][0].get("render_path") in (None, "")
            assert saved["tracks"][0].get("render_fingerprint") in (None, "")
            assert project_file.read_bytes() == baseline_bytes
            assert _sha256_file(project_file) == baseline_hash

            page.wait_for_selector(".job-card.canceled", timeout=8000)
            card_text = page.locator(".job-card.canceled").first.inner_text()
            assert "cancel" in card_text.lower(), card_text
            assert page.locator(".bdf-render-alert").count() == 0
            assert page_errors == []
            assert server_errors == []
            assert _unexpected_console_errors(console_errors) == []


def test_corrupt_project_json_recovery_e2e(tmp_path):
    playwright, chrome = _require_browser()
    data = tmp_path / "data"
    projects_dir = data / "projects"
    projects_dir.mkdir(parents=True)
    store = ProjectStore(projects_dir)
    good = store.create("Recovery Good")
    corrupt_id = "corrupt_recovery"
    corrupt_path = projects_dir / f"{corrupt_id}.bdfproj"
    corrupt_bytes = b'{"id": "corrupt_recovery", "title": "Broken Project", "tracks": ['
    corrupt_path.write_bytes(corrupt_bytes)
    corrupt_hash = _sha256_bytes(corrupt_bytes)

    with running_server(tmp_path, fixture=True) as (base, _):
        listing = _HTTP.get(f"{base}/api/projects", timeout=5)
        assert listing.status_code == 200
        entries = listing.json()
        corrupt_entry = next(item for item in entries if item["id"] == corrupt_id)
        assert corrupt_entry["corrupt"] is True
        assert corrupt_entry["openable"] is False
        assert corrupt_entry["file_name"] == corrupt_path.name
        assert "unreadable or invalid" in corrupt_entry["error"]
        good_entry = next(item for item in entries if item["id"] == good.id)
        assert not good_entry.get("corrupt")
        assert good_entry.get("openable") is not False

        direct = _HTTP.get(f"{base}/api/projects/{corrupt_id}", timeout=5)
        assert direct.status_code == 422
        detail = direct.json()["detail"]
        assert "unreadable or invalid" in detail
        assert corrupt_path.name in detail

        good_payload = _HTTP.get(f"{base}/api/projects/{good.id}", timeout=5).json()
        overwrite_payload = {**good_payload, "id": corrupt_id, "title": "Overwrite Attempt"}
        put = _HTTP.put(
            f"{base}/api/projects/{corrupt_id}", json=overwrite_payload, timeout=10
        )
        assert put.status_code == 422
        assert "unreadable or invalid" in put.text
        duplicate = _HTTP.post(f"{base}/api/projects/{corrupt_id}/duplicate", timeout=10)
        assert duplicate.status_code == 422
        assert corrupt_path.read_bytes() == corrupt_bytes
        assert _sha256_file(corrupt_path) == corrupt_hash

        with browser_session(playwright, chrome) as page:
            console_errors, page_errors, server_errors = _attach_trackers(page)
            page.goto(f"{base}/?qa=golden-chaos-corrupt", wait_until="networkidle")
            page.wait_for_selector(".title-input", timeout=10000)
            page.wait_for_selector(".arrangement-view canvas", timeout=10000)
            assert page.locator(".first-run-welcome").count() == 0, (
                "recoverable corrupt project data must not show the first-run welcome wizard"
            )
            assert page.locator(".title-input").input_value() == "Recovery Good"

            quick_values = page.locator("select.project-select option").evaluate_all(
                "options => options.map(option => option.value)"
            )
            assert corrupt_id not in quick_values
            assert good.id in quick_values

            page.locator("button[aria-label='Project manager']").click()
            corrupt_row = page.locator(".project-manager-row.corrupt")
            corrupt_row.wait_for(state="visible", timeout=5000)
            row_text = corrupt_row.inner_text()
            assert corrupt_path.name in row_text
            assert "unreadable or invalid" in row_text.lower()
            assert corrupt_row.locator(".project-open-button").is_disabled()
            assert corrupt_row.locator("button[title='Duplicate project']").count() == 0
            assert corrupt_row.locator("button[title='Pin project']").count() == 0
            assert corrupt_path.read_bytes() == corrupt_bytes

            page.evaluate(
                "id => window.localStorage.setItem('bdf_studio_current_project_id', id)",
                corrupt_id,
            )
            page.reload(wait_until="networkidle")
            page.wait_for_selector(".title-input", timeout=10000)
            assert page.locator(".title-input").input_value() == "Recovery Good"

            restored = Project(id=corrupt_id, title="Restored Project", bpm=100)
            restored_track = restored.add_track(
                Track(name="Restored Vocal", type=TrackType.VOCAL)
            )
            restored_track.notes.append(
                Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="你", velocity=90)
            )
            restored.save(corrupt_path)
            assert corrupt_path.read_bytes() != corrupt_bytes

            page.reload(wait_until="networkidle")
            page.wait_for_selector(".title-input", timeout=10000)
            page.wait_for_selector(".arrangement-view canvas", timeout=10000)
            assert page.locator(".first-run-welcome").count() == 0
            if page.locator(".title-input").input_value() != "Restored Project":
                page.locator("button[aria-label='Project manager']").click()
                page.wait_for_selector(".project-manager-list", timeout=5000)
                restored_row = page.locator(".project-manager-row", has_text="Restored Project").first
                assert restored_row.locator(".project-open-button").is_enabled()
                restored_row.locator(".project-open-button").click()
                page.wait_for_function(
                    "() => document.querySelector('.title-input')?.value === 'Restored Project'",
                    timeout=8000,
                )
            assert page.locator(".title-input").input_value() == "Restored Project"

            page.locator("button[aria-label='Project manager']").click()
            page.wait_for_selector(".project-manager-list", timeout=5000)
            assert page.locator(".project-manager-row.corrupt").count() == 0
            restored_row = page.locator(".project-manager-row", has_text="Restored Project").first
            assert restored_row.locator(".project-open-button").is_enabled()
            page.keyboard.press("Escape")

            restored_api = _HTTP.get(f"{base}/api/projects/{corrupt_id}", timeout=5)
            assert restored_api.status_code == 200
            restored_payload = restored_api.json()
            assert restored_payload["title"] == "Restored Project"
            assert restored_payload["tracks"][0]["notes"][0]["lyric"] == "你"

            title_input = page.locator(".title-input")
            title_input.fill("Restored Project Edited")
            title_input.press("Tab")
            edited = _wait_until(
                lambda: _HTTP.get(f"{base}/api/projects/{corrupt_id}", timeout=3).json(),
                lambda payload: payload["title"] == "Restored Project Edited",
                timeout=6.0,
                description="restored project title edit to save",
            )
            assert edited["tracks"][0]["notes"][0]["lyric"] == "你"
            disk_payload = json.loads(corrupt_path.read_text(encoding="utf-8"))
            assert disk_payload["title"] == "Restored Project Edited"
            assert disk_payload["tracks"][0]["notes"][0]["lyric"] == "你"
            good_after = _HTTP.get(f"{base}/api/projects/{good.id}", timeout=5)
            assert good_after.status_code == 200
            assert good_after.json()["title"] == "Recovery Good"

            assert page_errors == []
            assert server_errors == []
            assert _unexpected_console_errors(console_errors) == []


def test_special_characters_and_long_lyrics_boundaries_e2e(tmp_path):
    playwright, chrome = _require_browser()
    with running_server(tmp_path, fixture=True) as (base, data):
        project = _HTTP.post(
            f"{base}/api/projects", json={"title": "Lyrics Edge Project"}, timeout=10
        ).json()
        project_id = project["id"]
        track_id = project["tracks"][0]["id"]
        project_file = data / "projects" / f"{project_id}.bdfproj"

        safe_lyric = "你好，世界！ 你好, 世界!"
        safe_response = _HTTP.post(
            f"{base}/api/projects/{project_id}/tracks/{track_id}/notes",
            json={
                "start_ticks": 0,
                "duration_ticks": 480,
                "pitch": 60,
                "lyric": safe_lyric,
                "velocity": 90,
            },
            timeout=10,
        )
        assert safe_response.status_code == 200, safe_response.text
        safe_note = safe_response.json()
        assert safe_note["lyric"] == safe_lyric
        assert len(safe_note.get("phonemes") or []) > 0
        disk_after_safe = json.loads(project_file.read_text(encoding="utf-8"))
        assert disk_after_safe["tracks"][0]["notes"][0]["lyric"] == safe_lyric

        baseline_bytes = project_file.read_bytes()
        baseline_hash = _sha256_bytes(baseline_bytes)
        rejected_cases = [
            ("<script>alert(1)</script>", "<"),
            ('"double quotes" & <tag>', '"'),
            ("你好🎤", "🎤"),
            ("line1\n你好", "l"),
            ("你好_world", "_"),
        ]
        for lyric, offending in rejected_cases:
            rejected = _HTTP.post(
                f"{base}/api/projects/{project_id}/tracks/{track_id}/notes",
                json={
                    "start_ticks": 1920,
                    "duration_ticks": 240,
                    "pitch": 64,
                    "lyric": lyric,
                    "velocity": 90,
                },
                timeout=10,
            )
            assert rejected.status_code == 422, (lyric, rejected.status_code, rejected.text)
            detail = rejected.json()["detail"]
            assert "unsupported character" in detail, detail
            assert offending in detail, (offending, detail)
            assert project_file.read_bytes() == baseline_bytes
            assert _sha256_file(project_file) == baseline_hash
            saved = _HTTP.get(f"{base}/api/projects/{project_id}", timeout=5).json()
            assert len(saved["tracks"][0]["notes"]) == 1

        long_lyric = "啊" * 5000
        long_started = time.monotonic()
        long_response = _HTTP.post(
            f"{base}/api/projects/{project_id}/tracks/{track_id}/notes",
            json={
                "start_ticks": 480,
                "duration_ticks": 480,
                "pitch": 62,
                "lyric": long_lyric,
                "velocity": 90,
            },
            timeout=15,
        )
        assert time.monotonic() - long_started < 10.0
        assert long_response.status_code == 200, long_response.text
        long_note = long_response.json()
        assert long_note["lyric"] == long_lyric
        assert len(long_note["lyric"]) == 5000
        assert len(long_note.get("phonemes") or []) > 0

        saved = _HTTP.get(f"{base}/api/projects/{project_id}", timeout=5).json()
        notes = sorted(saved["tracks"][0]["notes"], key=lambda item: item["start_ticks"])
        assert notes[1]["lyric"] == long_lyric
        disk_after_long = json.loads(project_file.read_text(encoding="utf-8"))
        disk_notes = sorted(
            disk_after_long["tracks"][0]["notes"], key=lambda item: item["start_ticks"]
        )
        assert disk_notes[1]["lyric"] == long_lyric
        after_long_bytes = project_file.read_bytes()
        after_long_hash = _sha256_bytes(after_long_bytes)

        over_limit = _HTTP.post(
            f"{base}/api/projects/{project_id}/render/add-layer/candidates",
            json={
                "layer_type": "backing_vocals",
                "caption": "style",
                "start_s": 0.0,
                "end_s": 1.0,
                "lyrics": "x" * 4097,
            },
            timeout=10,
        )
        assert over_limit.status_code == 422
        assert (
            "Add a Layer backing reference lyrics must be at most 4096 characters"
            in over_limit.json()["detail"]
        )
        at_limit = _HTTP.post(
            f"{base}/api/projects/{project_id}/render/add-layer/candidates",
            json={
                "layer_type": "backing_vocals",
                "caption": "style",
                "start_s": 0.0,
                "end_s": 1.0,
                "lyrics": "x" * 4096,
            },
            timeout=10,
        )
        assert at_limit.status_code == 422
        assert "at most 4096 characters" not in at_limit.json()["detail"]
        enhance_over_limit = _HTTP.post(
            f"{base}/api/projects/{project_id}/render/music-enhance",
            json={
                "start_s": 0.0,
                "end_s": 1.0,
                "caption": "style",
                "lyrics": "x" * 4097,
            },
            timeout=10,
        )
        assert enhance_over_limit.status_code == 422
        assert (
            "music enhancement lyrics must be at most 4096 characters"
            in enhance_over_limit.json()["detail"]
        )
        assert project_file.read_bytes() == after_long_bytes
        assert _sha256_file(project_file) == after_long_hash

        with browser_session(playwright, chrome) as page:
            console_errors, page_errors, server_errors = _attach_trackers(page)
            _open_app(page, base, "golden-chaos-lyrics")
            assert page.locator(".title-input").input_value() == "Lyrics Edge Project"
            page.wait_for_selector(".piano-roll-canvas", timeout=10000)
            page.wait_for_timeout(400)

            saved = _HTTP.get(f"{base}/api/projects/{project_id}", timeout=5).json()
            notes = sorted(saved["tracks"][0]["notes"], key=lambda item: item["start_ticks"])
            assert len(notes) == 2
            assert notes[0]["lyric"] == safe_lyric
            assert notes[1]["lyric"] == long_lyric
            assert len(notes[1]["lyric"]) == 5000
            assert project_file.read_bytes() == after_long_bytes
            assert _sha256_file(project_file) == after_long_hash
            assert page_errors == []
            assert server_errors == []
            assert _unexpected_console_errors(console_errors) == []


def test_frozen_track_edit_rejected_and_disk_unchanged_e2e(tmp_path):
    playwright, chrome = _require_browser()
    data = tmp_path / "data"
    project = Project(title="Frozen Edge Project", bpm=120, ppq=480)
    keys = project.add_track(Track(name="Keys", type=TrackType.MIDI))
    keys.midi_clips.append(
        MidiClip(
            start_ticks=0,
            duration_ticks=960,
            notes=[
                MidiNote(start_ticks=0, duration_ticks=480, pitch=69, velocity=104)
            ],
        )
    )
    ProjectStore(data / "projects").save(project)
    project_file = data / "projects" / f"{project.id}.bdfproj"

    with running_server(tmp_path, fixture=True) as (base, _):
        freeze = _HTTP.post(
            f"{base}/api/projects/{project.id}/tracks/{keys.id}/freeze", timeout=30
        )
        assert freeze.status_code == 200, freeze.text
        freeze_payload = freeze.json()
        frozen = freeze_payload["track"]["frozen"]
        assert frozen is not None
        assert frozen["audio_clip_id"] == freeze_payload["clip"]["id"]
        frozen_audio = Path(freeze_payload["clip"]["path"])
        assert frozen_audio.is_file()

        baseline_bytes = project_file.read_bytes()
        baseline_hash = _sha256_bytes(baseline_bytes)
        uploads = data / "uploads"
        uploads_snapshot = {
            str(path.relative_to(data)): _sha256_file(path)
            for path in sorted(uploads.rglob("*"))
            if path.is_file()
        }

        saved = _HTTP.get(f"{base}/api/projects/{project.id}", timeout=5).json()
        mutated = json.loads(json.dumps(saved))
        mutated["tracks"][0]["midi_clips"][0]["notes"][0]["pitch"] = 70
        put = _HTTP.put(f"{base}/api/projects/{project.id}", json=mutated, timeout=10)
        assert put.status_code == 422, put.text
        assert "frozen" in put.json()["detail"].lower()
        assert project_file.read_bytes() == baseline_bytes
        assert _sha256_file(project_file) == baseline_hash

        locked_effect = _HTTP.post(
            f"{base}/api/projects/{project.id}/tracks/{keys.id}/effects",
            json={"type": "studio_reverb"},
            timeout=10,
        )
        assert locked_effect.status_code == 422, locked_effect.text
        assert "frozen" in locked_effect.json()["detail"].lower()
        assert project_file.read_bytes() == baseline_bytes
        assert _sha256_file(project_file) == baseline_hash

        clip_id = saved["tracks"][0]["midi_clips"][0]["id"]
        locked_delete = _HTTP.delete(
            f"{base}/api/projects/{project.id}/midi-clips/{clip_id}", timeout=10
        )
        assert locked_delete.status_code == 422, locked_delete.text
        assert "frozen" in locked_delete.json()["detail"].lower()
        assert project_file.read_bytes() == baseline_bytes
        assert _sha256_file(project_file) == baseline_hash

        locked_bounce = _HTTP.post(
            f"{base}/api/projects/{project.id}/tracks/{keys.id}/bounce-in-place",
            json={"clip_id": clip_id, "destination": "replace"},
            timeout=10,
        )
        assert locked_bounce.status_code == 422, locked_bounce.text
        assert "unfreeze" in locked_bounce.json()["detail"].lower()
        assert project_file.read_bytes() == baseline_bytes
        assert _sha256_file(project_file) == baseline_hash

        unchanged = _HTTP.get(f"{base}/api/projects/{project.id}", timeout=5).json()
        assert unchanged["tracks"][0]["frozen"]["audio_clip_id"] == frozen["audio_clip_id"]
        assert unchanged["tracks"][0]["midi_clips"][0]["notes"][0]["pitch"] == 69
        assert unchanged["tracks"][0]["effects"] == []
        assert unchanged["tracks"][0]["clips"][0]["id"] == frozen["audio_clip_id"]
        assert {
            str(path.relative_to(data)): _sha256_file(path)
            for path in sorted(uploads.rglob("*"))
            if path.is_file()
        } == uploads_snapshot

        with browser_session(playwright, chrome) as page:
            console_errors, page_errors, server_errors = _attach_trackers(page)
            _open_app(page, base, "golden-chaos-frozen")
            assert page.locator(".title-input").input_value() == "Frozen Edge Project"
            page.wait_for_selector(".freeze-badge", timeout=5000)

            arrangement = page.locator(".arrangement-view canvas").bounding_box()
            assert arrangement
            page.mouse.click(
                arrangement["x"] + 150, arrangement["y"] + 48, button="right"
            )
            page.wait_for_selector(".arrangement-context-menu", timeout=3000)
            # Arrangement context menu item names include their shortcut hint since Stage 4A.
            page.locator(".arrangement-context-menu").get_by_role("button", name=re.compile(r"^Delete\b")).click()
            page.wait_for_selector(".arrangement-tool-feedback .clip-tool-error", timeout=4000)
            banner = page.locator(".arrangement-tool-feedback .clip-tool-error").inner_text()
            assert "frozen" in banner.lower(), banner
            # Stage 4A renders arrangement feedback as a non-interactive status layer
            # (pointer-events: none), so it no longer needs a dismiss click.
            page.wait_for_timeout(200)

            assert project_file.read_bytes() == baseline_bytes
            assert _sha256_file(project_file) == baseline_hash
            assert frozen_audio.is_file()
            assert {
                str(path.relative_to(data)): _sha256_file(path)
                for path in sorted(uploads.rglob("*"))
                if path.is_file()
            } == uploads_snapshot
            final_state = _HTTP.get(f"{base}/api/projects/{project.id}", timeout=5).json()
            final_track = final_state["tracks"][0]
            assert final_track["frozen"]["audio_clip_id"] == frozen["audio_clip_id"]
            assert final_track["midi_clips"][0]["notes"][0]["pitch"] == 69
            assert final_track["effects"] == []
            assert any(
                clip["id"] == frozen["audio_clip_id"] for clip in final_track["clips"]
            )
            assert page_errors == []
            assert server_errors == []
            assert _unexpected_console_errors(console_errors) == []
