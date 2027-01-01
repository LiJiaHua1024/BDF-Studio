"""Block 4B F2 regression: the docked mixer FX / routing panel and the Studio Inspector drawer
share the right edge of the main window and must never be painted at the same time.

The production bundle in ``frontend/dist`` is exercised in a real browser: geometry comes from
``getBoundingClientRect`` and hit testing goes through ``document.elementFromPoint``.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from bdf_studio.core.models import AudioClip, BusTrack, Project, Track, TrackType
from bdf_studio.core.project_store import ProjectStore
from tests.browser_utils import (
    default_browser_executable,
    dismiss_first_run_welcome,
    loopback_auth_headers,
)
from tests.test_audio_file_drag_import import write_wav

ROOT = Path(__file__).resolve().parent.parent
RUN_DIR = ROOT / "artifacts" / "qa_runs" / "block4b_f1_f2"
SHOT_DIR = RUN_DIR / "screenshots"
AUDIT_PATH = RUN_DIR / "f2_dom_audit.json"
PORT = 8971
VIEWPORT = {"width": 1400, "height": 900}
DRAWER = ".studio-drawer-overlay"
FX_PANEL = ".mixer-fx-drawer.v2-fx-panel"
TRACK_NAME = "Lead"
BUS_NAME = "Drum Bus"


SNAPSHOT_JS = """() => {
  const describe = node => node ? {
    tag: node.tagName.toLowerCase(),
    id: node.id || '',
    className: typeof node.className === 'string' ? node.className : '',
    ariaLabel: node.getAttribute ? (node.getAttribute('aria-label') || '') : '',
    text: (node.textContent || '').replace(/\\s+/g, ' ').trim().slice(0, 48),
  } : null
  const probe = selector => {
    const el = document.querySelector(selector)
    if (!el) return null
    const rect = el.getBoundingClientRect()
    const x = rect.left + rect.width / 2
    const y = rect.top + rect.height / 2
    const hit = document.elementFromPoint(x, y)
    return {
      className: el.className,
      boundingBox: { left: rect.left, top: rect.top, right: rect.right, bottom: rect.bottom, width: rect.width, height: rect.height },
      centerPoint: { x, y },
      elementFromPoint: describe(hit),
      hitInside: Boolean(hit && el.contains(hit)),
    }
  }
  const grid = document.querySelector('.workspace-grid')
  const drawer = probe('.studio-drawer-overlay')
  return {
    viewport: { width: window.innerWidth, height: window.innerHeight },
    studioDrawer: drawer,
    studioDrawerRightGap: drawer ? window.innerWidth - drawer.boundingBox.right : null,
    fxPanel: probe('.mixer-fx-drawer.v2-fx-panel'),
    workspaceGridPaddingRight: grid ? getComputedStyle(grid).paddingRight : null,
  }
}"""


def wait_health(base: str) -> None:
    deadline = time.time() + 15
    while time.time() < deadline:
        try:
            if httpx.get(f"{base}/api/health", timeout=0.5, headers=loopback_auth_headers()).status_code == 200:
                return
        except Exception:
            time.sleep(0.1)
    raise RuntimeError("server did not start")


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_docked_mixer_panels_and_studio_drawer_never_overlap(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path(os.environ.get("BDF_STUDIO_CHROME") or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    data = tmp_path / "data"
    (data / "uploads").mkdir(parents=True)
    media = write_wav(data / "uploads" / "lead-tone.wav", 2.0, 220.0)
    project = Project(title="Block 4B F2 Drawer QA", bpm=120, ppq=480)
    lead = project.add_track(Track(name=TRACK_NAME, type=TrackType.AUDIO, volume=1.0))
    lead.clips.append(AudioClip(path=str(media), start_ticks=0, duration_ticks=1920, label="lead-tone"))
    project.add_bus(BusTrack(name=BUS_NAME))
    ProjectStore(data / "projects").save(project)

    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(data)
    env["BDF_STUDIO_PORT"] = str(PORT)
    env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
    server = subprocess.Popen(
        [sys.executable, "-m", "bdf_studio.server.app"],
        cwd=ROOT,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    base = f"http://127.0.0.1:{PORT}"
    errors: list[str] = []

    def attach_error_probes(page, label: str) -> None:
        page.on("console", lambda message: errors.append(f"{label} console: {message.text}") if message.type == "error" else None)
        page.on(
            "requestfailed",
            lambda request: errors.append(f"{label} request failed: {request.url}")
            if "ERR_ABORTED" not in str(request.failure or "").upper() and "/api/events" not in request.url
            else None,
        )

    SHOT_DIR.mkdir(parents=True, exist_ok=True)
    audit: dict = {
        "generated_by": "tests/test_block4b_mixer_drawer_e2e.py",
        "bundle": "frontend/dist",
        "viewport": VIEWPORT,
        "case_order": [],
        "cases": {},
    }

    def snapshot(page) -> dict:
        return page.evaluate(SNAPSHOT_JS)

    def record(name: str, snap: dict, **extra) -> None:
        entry = {"snapshot": snap}
        entry.update(extra)
        audit["case_order"].append(name)
        audit["cases"][name] = entry
        AUDIT_PATH.write_text(json.dumps(audit, ensure_ascii=False, indent=2), encoding="utf-8")

    def open_studio_drawer(page) -> None:
        if page.locator(DRAWER).count() == 0:
            page.locator(".studio-drawer-toggle").click()
        page.wait_for_selector(DRAWER, timeout=5000)
        page.wait_for_timeout(260)

    def click_studio_toggle(page) -> None:
        page.locator(".studio-drawer-toggle").click()

    def wait_fx_panel_gone(page) -> None:
        page.wait_for_function("() => !document.querySelector('.mixer-fx-drawer.v2-fx-panel')", timeout=5000)
        page.wait_for_timeout(260)

    def track_fx_button(page, track_id: str):
        return page.locator(f'.mixer-strip[data-track-id="{track_id}"] .fx-btn')

    def track_routing_button(page, track_id: str):
        return page.locator(f'.mixer-strip[data-track-id="{track_id}"] .route-btn')

    def assert_fx_panel_owns_right_edge(page, name: str, label: str, shot: str | None = None) -> dict:
        """Studio drawer must be gone and the panel centre must hit-test inside the panel."""
        page.wait_for_selector(FX_PANEL, timeout=5000)
        page.wait_for_timeout(320)
        snap = snapshot(page)
        record(name, snap, clicked=label, screenshot=shot)
        assert snap["studioDrawer"] is None, f"{name}: studio drawer stayed mounted behind {label}"
        assert snap["fxPanel"] is not None, f"{name}: {label} did not render the right-edge panel"
        assert snap["fxPanel"]["hitInside"] is True, (
            f"{name}: panel centre is covered by {snap['fxPanel']['elementFromPoint']}"
        )
        box = snap["fxPanel"]["boundingBox"]
        assert snap["viewport"]["width"] - box["right"] <= 2, f"{name}: panel is not flush with the right edge: {box}"
        if shot:
            page.screenshot(path=str(SHOT_DIR / shot), clip={"x": 640, "y": 40, "width": VIEWPORT["width"] - 640, "height": VIEWPORT["height"] - 40})
        return snap

    def assert_studio_drawer_owns_right_edge(page, name: str, label: str, shot: str | None = None) -> dict:
        """Opening a Studio Inspector tab must collapse the mixer panel and free the 316px gap."""
        page.wait_for_selector(DRAWER, timeout=5000)
        page.wait_for_timeout(320)
        snap = snapshot(page)
        record(name, snap, clicked=label, screenshot=shot)
        assert snap["fxPanel"] is None, f"{name}: mixer panel stayed mounted after {label}"
        assert snap["studioDrawer"] is not None, f"{name}: studio drawer did not open after {label}"
        assert snap["studioDrawer"]["hitInside"] is True, (
            f"{name}: drawer centre is covered by {snap['studioDrawer']['elementFromPoint']}"
        )
        assert snap["studioDrawerRightGap"] <= 2, f"{name}: drawer is {snap['studioDrawerRightGap']}px away from the right edge"
        # The open drawer reserves exactly its own width (340px). The stale docked-panel rule
        # (.workspace-grid:has(.v2-mixer-console .v2-fx-panel) { padding-right: 316px }) must not win.
        drawer_width = round(snap["studioDrawer"]["boundingBox"]["width"])
        assert snap["workspaceGridPaddingRight"] != "316px", (
            f"{name}: .workspace-grid still reserves the stale 316px FX gap"
        )
        assert snap["workspaceGridPaddingRight"] == f"{drawer_width}px", (
            f"{name}: .workspace-grid paddingRight={snap['workspaceGridPaddingRight']} does not match drawer width {drawer_width}px"
        )
        if shot:
            page.screenshot(path=str(SHOT_DIR / shot), clip={"x": 640, "y": 40, "width": VIEWPORT["width"] - 640, "height": VIEWPORT["height"] - 40})
        return snap

    try:
        wait_health(base)
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            context = browser.new_context(viewport=VIEWPORT, locale="en-US")
            page = context.new_page()
            attach_error_probes(page, "main")
            dismiss_first_run_welcome(page)
            page.goto(base + "/?qa=block4b-f1-f2", wait_until="networkidle")
            page.wait_for_selector(".arrangement-view canvas", timeout=8000)
            if page.locator(".mixer-panel").count() == 0:
                page.get_by_label("Toggle mixer", exact=True).click()
            page.wait_for_selector(".mixer-panel.v2-mixer-console", timeout=6000)
            page.wait_for_selector(f'.mixer-strip[data-track-id="{lead.id}"]', timeout=8000)
            page.wait_for_timeout(400)

            # 1. Studio Inspector open -> click mixer FX -> drawer collapses, FX panel is unobstructed.
            open_studio_drawer(page)
            track_fx_button(page, lead.id).click()
            assert_fx_panel_owns_right_edge(
                page,
                "01_fx_replaces_studio_drawer",
                f"track {TRACK_NAME} FX",
                "01_fx_replaces_studio_drawer.png",
            )

            # 2. FX panel open -> click top-bar Studio -> FX panel collapses, drawer is flush right.
            click_studio_toggle(page)
            assert_studio_drawer_owns_right_edge(
                page,
                "02_studio_replaces_fx_drawer",
                "top-bar Studio",
                "02_studio_replaces_fx_drawer.png",
            )
            # Closing the drawer again must not resurrect the old FX panel.
            click_studio_toggle(page)
            page.wait_for_function("() => !document.querySelector('.studio-drawer-overlay')", timeout=5000)
            page.wait_for_timeout(260)
            resurrect = snapshot(page)
            record("03_drawer_closed_does_not_restore_fx", resurrect)
            assert resurrect["fxPanel"] is None, "closing the Studio drawer resurrected the stale FX panel"
            assert resurrect["studioDrawer"] is None

            # 3. Same contract for the Routing panel.
            open_studio_drawer(page)
            track_routing_button(page, lead.id).click()
            routing_snap = assert_fx_panel_owns_right_edge(page, "04_routing_replaces_studio_drawer", f"track {TRACK_NAME} Out")
            assert "routing-drawer" in str(routing_snap["fxPanel"]["className"]), "Routing panel did not render .routing-drawer"
            click_studio_toggle(page)
            assert_studio_drawer_owns_right_edge(page, "05_studio_replaces_routing_drawer", "top-bar Studio")

            # 4. Bus and Master channels follow the same mutual exclusion.
            open_studio_drawer(page)
            page.get_by_label(f"{BUS_NAME} bus insert effects", exact=True).click()
            assert_fx_panel_owns_right_edge(page, "06_bus_fx_replaces_studio_drawer", f"bus {BUS_NAME} FX")
            click_studio_toggle(page)
            assert_studio_drawer_owns_right_edge(page, "07_studio_replaces_bus_fx_drawer", "top-bar Studio")

            open_studio_drawer(page)
            page.locator(".mixer-master-strip .channel-fx-slot.is-add").click()
            assert_fx_panel_owns_right_edge(page, "08_master_fx_replaces_studio_drawer", "master FX rack")
            click_studio_toggle(page)
            assert_studio_drawer_owns_right_edge(page, "09_studio_replaces_master_fx_drawer", "top-bar Studio")

            # 5. Closing the FX panel restores the full-width workspace.
            click_studio_toggle(page)
            page.wait_for_function("() => !document.querySelector('.studio-drawer-overlay')", timeout=5000)
            page.wait_for_timeout(200)
            track_fx_button(page, lead.id).click()
            page.wait_for_selector(FX_PANEL, timeout=5000)
            page.wait_for_timeout(300)
            opened = snapshot(page)
            record("10_fx_open_without_drawer", opened)
            assert opened["fxPanel"] is not None and opened["fxPanel"]["hitInside"] is True
            assert opened["workspaceGridPaddingRight"] == "316px", (
                f"open FX panel should reserve the 316px right edge, got {opened['workspaceGridPaddingRight']}"
            )
            track_fx_button(page, lead.id).click()
            wait_fx_panel_gone(page)
            closed = snapshot(page)
            record("11_fx_closed_restores_full_width", closed)
            assert closed["fxPanel"] is None
            assert closed["workspaceGridPaddingRight"] == "0px", (
                f"closing the FX panel kept paddingRight={closed['workspaceGridPaddingRight']}"
            )
            assert closed["studioDrawer"] is None

            # 6. The popped-out mixer (isSubWindow=true) keeps its own FX/routing toggling.
            with context.expect_page(timeout=8000) as popup_info:
                page.get_by_label("Pop out Mixer window", exact=True).click()
            popup = popup_info.value
            attach_error_probes(popup, "popup")
            popup.wait_for_load_state("domcontentloaded")
            popup.wait_for_selector(".mixer-panel.is-subwindow", timeout=8000)
            popup.wait_for_selector(f'.mixer-panel.is-subwindow .mixer-strip[data-track-id="{lead.id}"]', timeout=8000)
            popup.wait_for_timeout(300)
            popup.locator(f'.mixer-panel.is-subwindow .mixer-strip[data-track-id="{lead.id}"] .fx-btn').click()
            popup.wait_for_selector(FX_PANEL, timeout=5000)
            popup.wait_for_timeout(260)
            popup_fx = popup.locator(FX_PANEL)
            assert popup_fx.count() == 1
            assert "routing-drawer" not in str(popup_fx.get_attribute("class"))
            popup.locator(f'.mixer-panel.is-subwindow .mixer-strip[data-track-id="{lead.id}"] .route-btn').click()
            popup.wait_for_selector(".routing-drawer", timeout=5000)
            popup.wait_for_timeout(260)
            sub_snap = popup.evaluate(SNAPSHOT_JS)
            record("12_subwindow_routing_replaces_fx", sub_snap)
            assert sub_snap["fxPanel"] is not None and "routing-drawer" in str(sub_snap["fxPanel"]["className"])
            assert sub_snap["studioDrawer"] is None
            popup.locator(f'.mixer-panel.is-subwindow .mixer-strip[data-track-id="{lead.id}"] .route-btn').click()
            popup.wait_for_function("() => !document.querySelector('.mixer-fx-drawer.v2-fx-panel')", timeout=5000)
            popup.close()

            browser.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=5)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait(timeout=5)

    assert errors == [], "browser console/network errors:\n" + "\n".join(errors)
