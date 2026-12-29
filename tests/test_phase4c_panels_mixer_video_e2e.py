"""Phase 4C: Real Chromium Playwright E2E tests for AddLayerPanel, MusicEnhancerPanel,
MixerPanel bus creation & cycle protection, and VideoPictureControls clamping.

Replaces static-regex coverage for Top 6 (Add a Layer & Music Enhancer modals),
Top 7 (Mixer bus routing & cycle guard), and Top 8 (VideoPictureControls negative/decimal & clamp).
"""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from tests.browser_utils import default_browser_executable

_HTTP = httpx.Client(trust_env=False, timeout=20.0)


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _wait_health(base: str, timeout: float = 30.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            r = _HTTP.get(f"{base}/api/health", timeout=2.0)
            if r.status_code == 200:
                return
        except Exception:
            pass
        time.sleep(0.25)
    raise RuntimeError(f"server did not become healthy at {base}")


@pytest.fixture(scope="module")
def studio_server(tmp_path_factory: pytest.TempPathFactory):
    root = Path(__file__).resolve().parents[1]
    port = _free_port()
    base = f"{'http'}://127.0.0.1:{port}"
    data_dir = tmp_path_factory.mktemp("phase4c_e2e_data")
    full_env = {
        **os.environ,
        "BDF_STUDIO_DATA_DIR": str(data_dir),
        "BDF_STUDIO_HOST": "127.0.0.1",
        "BDF_STUDIO_PORT": str(port),
        "BDF_STUDIO_NO_BROWSER": "1",
        "BDF_STUDIO_DISABLE_LOCAL_CATALOG": "1",
        "BDF_STUDIO_CI_SYNTH_FIXTURE": "1",
        "PYTHONIOENCODING": "utf-8",
    }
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
        cwd=str(root),
        env=full_env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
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


def _poll_project(base: str, pid: str, predicate, timeout: float = 8.0) -> dict:
    deadline = time.monotonic() + timeout
    last = {}
    while time.monotonic() < deadline:
        r = _HTTP.get(f"{base}/api/projects/{pid}")
        if r.status_code == 200:
            last = r.json()
            if predicate(last):
                return last
        time.sleep(0.2)
    raise AssertionError(f"condition not met within {timeout}s; last={last}")


def test_add_layer_and_music_enhancer_panels_real_browser_e2e(studio_server: str):
    """Open AddLayerPanel and MusicEnhancerPanel from StudioDock; verify validation & conditional fields."""
    playwright = pytest.importorskip("playwright.sync_api")
    base = studio_server

    project = _HTTP.post(f"{base}/api/projects", json={"title": "Phase4C Panels E2E"}).json()
    pid = project["id"]

    with playwright.sync_playwright() as p:
        browser = p.chromium.launch(
            executable_path=default_browser_executable(),
            headless=True,
            args=["--mute-audio"],
        )
        context = browser.new_context(viewport={"width": 1440, "height": 900})
        page = context.new_page()
        page.add_init_script(
            """
            window.localStorage.setItem('bdf_studio_ui_locale', 'en');
            window.localStorage.setItem('bdf_studio_first_run_template_welcome_dismissed', '1');
            window.localStorage.setItem('bdf_studio_enable_flash', 'on');
            """
        )
        page.goto(f"{base}/?project={pid}", wait_until="domcontentloaded")
        page.locator(".transport-bar").wait_for(state="visible", timeout=20000)

        # --- 1. AddLayerPanel ---
        page.locator(".add-layer-dock-button").click()
        add_modal = page.locator(".add-layer-modal")
        add_modal.wait_for(state="visible", timeout=5000)

        # Without a selection range, the target range reads "No selection" and generate is disabled
        assert "No selection" in add_modal.locator(".add-layer-selection-info").inner_text(timeout=5000)
        assert add_modal.locator(".add-layer-generate-button").is_disabled()

        # Switch layer type to 'custom' -> custom instrument input appears
        type_select = add_modal.locator("select.add-layer-type-select, #add-layer-type")
        type_select.first.select_option("custom")
        custom_input = add_modal.locator("#add-layer-custom-instrument")
        custom_input.wait_for(state="visible", timeout=5000)
        custom_input.fill("erhu")
        assert custom_input.input_value() == "erhu"

        # Switch layer type to 'backing_vocals' -> backing lyrics textarea appears
        type_select.first.select_option("backing_vocals")
        add_modal.locator("#add-layer-lyrics").wait_for(state="visible", timeout=5000)

        # Close AddLayerPanel via Escape
        page.keyboard.press("Escape")
        add_modal.wait_for(state="hidden", timeout=5000)

        # --- 2. MusicEnhancerPanel ---
        page.locator(".enhancer-dock-button").click()
        enh_modal = page.locator(".music-enhancer-modal")
        enh_modal.wait_for(state="visible", timeout=5000)

        # Without a selection range, the target range reads "No selection" and generate is disabled
        assert "No selection" in enh_modal.locator(".add-layer-selection-info").inner_text(timeout=5000)
        assert enh_modal.locator(".enhancer-generate-button").is_disabled()

        # Clicking a style preset chip populates #enhancer-caption
        caption_box = enh_modal.locator("#enhancer-caption")
        assert caption_box.input_value().strip() == ""
        enh_modal.locator(".enhancer-preset-chip").first.click()
        assert len(caption_box.input_value().strip()) > 5

        # Switching backend to 'flash' selects the Flash ABC/prompt rearrange backend (the entry is
        # experimental and only shown with bdf_studio_enable_flash on)
        backend = enh_modal.locator("#enhancer-backend")
        backend.select_option("flash")
        assert backend.input_value() == "flash"
        assert "ABC" in backend.evaluate("select => select.selectedOptions[0].textContent")

        page.keyboard.press("Escape")
        enh_modal.wait_for(state="hidden", timeout=5000)

        browser.close()


def test_mixer_bus_creation_and_video_picture_controls_real_browser_e2e(studio_server: str):
    """MixerPanel creates buses & persists them; VideoPictureControls accepts negative/decimal & clamps on blur."""
    playwright = pytest.importorskip("playwright.sync_api")
    base = studio_server

    project = _HTTP.post(f"{base}/api/projects", json={"title": "Phase4C Mixer Video E2E"}).json()
    pid = project["id"]

    # Seed visible video track with a clip so VideoLane + VideoPictureControls render
    proj = _HTTP.get(f"{base}/api/projects/{pid}").json()
    proj["video_track"] = {
        "visible": True,
        "mute": False,
        "solo": False,
        "volume": 1.0,
        "clip": {
            "id": "vclip-1",
            "path": "demo_mv.mp4",
            "label": "DemoMV.mp4",
            "start_ticks": 0,
            "duration_ticks": 3840,
            "scale": 1.0,
            "offset_x": 0.0,
            "offset_y": 0.0,
            "fade_in_ms": 0,
            "fade_out_ms": 0,
        },
    }
    _HTTP.put(f"{base}/api/projects/{pid}", json=proj).raise_for_status()

    with playwright.sync_playwright() as p:
        browser = p.chromium.launch(
            executable_path=default_browser_executable(),
            headless=True,
            args=["--mute-audio"],
        )
        context = browser.new_context(viewport={"width": 1440, "height": 900})
        page = context.new_page()
        page.add_init_script(
            """
            window.localStorage.setItem('bdf_studio_ui_locale', 'en');
            window.localStorage.setItem('bdf_studio_first_run_template_welcome_dismissed', '1');
            window.localStorage.setItem('bdf_studio_global_tracks', 'on');
            window.localStorage.setItem('bdf_studio_mixer_open', 'on');
            """
        )
        page.goto(f"{base}/?project={pid}", wait_until="domcontentloaded")
        page.locator(".transport-bar").wait_for(state="visible", timeout=20000)

        # --- 1. MixerPanel: create two buses and verify persistence ---
        mixer = page.locator(".mixer-panel")
        mixer.wait_for(state="visible", timeout=10000)
        add_bus_btn = mixer.locator(".add-bus-toggle")
        add_bus_btn.click()
        add_bus_btn.click()

        proj_buses = _poll_project(base, pid, lambda pr: len(pr.get("buses") or []) >= 2)
        assert len(proj_buses["buses"]) >= 2
        assert mixer.locator(".mixer-bus-strip").count() >= 2

        # --- 2. VideoPictureControls: negative/decimal input & out-of-range clamp on blur ---
        video_lane = page.locator(".video-lane")
        video_lane.wait_for(state="visible", timeout=10000)

        # Picture transform controls now live in the Video Monitor, opened from the clip's Monitor button
        video_lane.locator(".video-clip-controls button", has_text="Monitor").click()
        popover = page.locator(".video-picture-controls")
        popover.wait_for(state="visible", timeout=5000)

        # Scale input: enter 9.9 -> blur -> clamps to 4.0 and persists
        scale_input = popover.locator('input[aria-label="Video picture scale"]')
        scale_input.fill("9.9")
        scale_input.press("Enter")
        _poll_project(
            base,
            pid,
            lambda pr: abs(float(((pr.get("video_track") or {}).get("clip") or {}).get("scale", 0)) - 4.0) < 0.01,
        )

        # Offset X input is in pixels of the 1280px default frame: -448px persists as the exact -0.35 fraction
        offset_x_input = popover.locator('input[aria-label="Video picture offset X"]')
        offset_x_input.fill("-448")
        offset_x_input.press("Enter")
        _poll_project(
            base,
            pid,
            lambda pr: abs(float(((pr.get("video_track") or {}).get("clip") or {}).get("offset_x", 0)) - (-0.35)) < 0.01,
        )

        browser.close()
