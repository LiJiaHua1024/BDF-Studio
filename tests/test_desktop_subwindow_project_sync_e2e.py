import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from bdf_studio.core.models import Project, Track, TrackType
from bdf_studio.core.project_store import ProjectStore
from tests.browser_utils import default_browser_executable

ROOT = Path(__file__).resolve().parent.parent

# Since 36ca9b89 the subwindow only reports its project association from inside the Tauri
# WebView (URL flags such as ?desktop=1 can no longer spoof desktop mode), so the desktop
# report tests run with a minimal Tauri IPC bridge.
TAURI_IPC_MOCK = """
window.__TAURI__ = {
  core: {
    invoke(cmd) {
      if (cmd === 'get_desktop_token') return Promise.resolve('subwindow-sync-e2e-token');
      if (cmd === 'take_initial_open_file') return Promise.resolve(null);
      return Promise.resolve({ ok: true });
    },
  },
};
"""


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _wait_health(base: str) -> None:
    deadline = time.time() + 30
    with httpx.Client(trust_env=False, timeout=3.0) as client:
        while time.time() < deadline:
            try:
                if client.get(f"{base}/api/health").status_code == 200:
                    return
            except Exception:
                time.sleep(0.1)
    raise RuntimeError("server did not start")


def _save_project(store: ProjectStore, title: str, track_name: str) -> Project:
    project = Project(title=title)
    project.add_track(Track(name=track_name, type=TrackType.VOCAL))
    store.save(project)
    return project


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_restored_mixer_prefers_current_project_over_stale_url_project(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    store = ProjectStore(tmp_path / "data" / "projects")
    stale = _save_project(store, "Stale Project", "AAAA stale project")
    current = _save_project(store, "Current Project", "BBBB current project")

    port = _free_port()
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(tmp_path / "data")
    env["BDF_STUDIO_PORT"] = str(port)
    env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
    server = subprocess.Popen(
        [sys.executable, "-m", "bdf_studio.server.app"],
        cwd=ROOT,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    base = f"http://127.0.0.1:{port}"
    browser = None
    try:
        _wait_health(base)
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(
                headless=True,
                executable_path=str(chrome),
                args=["--no-sandbox", "--autoplay-policy=no-user-gesture-required", "--mute-audio"],
            )
            try:
                context = browser.new_context(viewport={"width": 980, "height": 580})
                context.add_init_script(
                    "window.localStorage.setItem('bdf_studio_current_project_id', "
                    + json.dumps(current.id)
                    + ")"
                )
                page = context.new_page()
                page.goto(f"{base}/?desktop=1&window=mixer&project={stale.id}", wait_until="networkidle")
                page.wait_for_selector(".bdf-subwindow-mixer .mixer-panel.is-subwindow", timeout=8000)
                mixer_text = page.locator(".bdf-subwindow-mixer").inner_text()
                assert "BBBB current project" in mixer_text
                assert "AAAA stale project" not in mixer_text
                context.close()

                # The explicit URL project remains a useful fallback when no current
                # workstation project has been remembered for this origin.
                fallback_context = browser.new_context(viewport={"width": 980, "height": 580})
                fallback = fallback_context.new_page()
                fallback.goto(f"{base}/?desktop=1&window=mixer&project={stale.id}", wait_until="networkidle")
                fallback.wait_for_selector(".bdf-subwindow-mixer .mixer-panel.is-subwindow", timeout=8000)
                assert "AAAA stale project" in fallback.locator(".bdf-subwindow-mixer").inner_text()
                fallback_context.close()

                # Browser popups/direct links are not native shell restoration: an
                # explicit project URL continues to win over the remembered project.
                popup_context = browser.new_context(viewport={"width": 980, "height": 580})
                popup_context.add_init_script(
                    "window.localStorage.setItem('bdf_studio_current_project_id', "
                    + json.dumps(current.id)
                    + ")"
                )
                popup = popup_context.new_page()
                popup.goto(f"{base}/?window=mixer&project={stale.id}", wait_until="networkidle")
                popup.wait_for_selector(".bdf-subwindow-mixer .mixer-panel.is-subwindow", timeout=8000)
                assert "AAAA stale project" in popup.locator(".bdf-subwindow-mixer").inner_text()
                popup_context.close()
            finally:
                browser.close()
                browser = None
    finally:
        if browser is not None:
            browser.close()
        server.terminate()
        try:
            server.wait(timeout=5)
        except subprocess.TimeoutExpired:
            server.kill()


FAKE_DESKTOP_SERVER = r"""
import sys

from bdf_studio.core.desktop_state import DesktopStateStore
from bdf_studio.server import app as server_app


class FakeDesktopManager:
    def __init__(self, state_store: DesktopStateStore):
        self._state = state_store
        self._open_kinds: set[str] = set()

    def capabilities(self):
        return {
            "desktop_mode": True,
            "backend": "tauri",
            "supports_subwindows": True,
            "frameless": True,
            "window_chrome": "frameless",
            "open_windows": sorted(self._open_kinds),
            "available_kinds": ["mixer", "video", "setup", "jobs"],
        }

    def open_window(self, kind: str, project_id: str | None = None):
        self._open_kinds.add(kind)
        self._state.record_subwindow_open(kind, open=True, project_id=project_id)
        self._state.flush()
        return {"ok": True, "kind": kind, "project_id": project_id}

    def close_window(self, kind: str):
        self._open_kinds.discard(kind)
        self._state.record_subwindow_open(kind, open=False)
        self._state.flush()
        return {"ok": True, "kind": kind}

    def record_window_project(self, kind: str, project_id: str | None):
        self._state.record_subwindow_open(kind, open=kind in self._open_kinds, project_id=project_id)
        self._state.flush()
        return {"ok": True, "kind": kind, "project_id": project_id}

    def set_title(self, title: str):
        return {"ok": True, "title": title}


base_url, state_path, project_id, port = sys.argv[1:5]
manager = FakeDesktopManager(DesktopStateStore(state_path, debounce_seconds=0))
manager.open_window("mixer", project_id=project_id)
server_app.set_desktop_window_manager(manager)
server_app.run(["--host", "127.0.0.1", "--port", port])
"""


def _write_fake_desktop_server(tmp_path: Path) -> Path:
    script = tmp_path / "fake_desktop_sync_server.py"
    script.write_text(FAKE_DESKTOP_SERVER, encoding="utf-8")
    return script


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_mixer_subwindow_reports_followed_project_to_desktop_state(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    store = ProjectStore(tmp_path / "data" / "projects")
    stale = _save_project(store, "Restore Stale", "AAAA stale restore")
    current = _save_project(store, "Restore Current", "BBBB current restore")
    state_path = tmp_path / "data" / "desktop_state.json"
    port = _free_port()
    base = f"http://127.0.0.1:{port}"
    script = _write_fake_desktop_server(tmp_path)

    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(tmp_path / "data")
    env["BDF_STUDIO_PORT"] = str(port)
    env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
    server = subprocess.Popen(
        [sys.executable, str(script), base, str(state_path), stale.id, str(port)],
        cwd=ROOT,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    browser = None
    try:
        _wait_health(base)
        initial_state = json.loads(state_path.read_text(encoding="utf-8"))
        assert initial_state["subwindows"]["mixer"]["project_id"] == stale.id

        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(
                headless=True,
                executable_path=str(chrome),
                args=["--no-sandbox", "--autoplay-policy=no-user-gesture-required", "--mute-audio"],
            )
            try:
                context = browser.new_context(viewport={"width": 980, "height": 580})
                context.add_init_script(
                    "window.localStorage.setItem('bdf_studio_current_project_id', "
                    + json.dumps(current.id)
                    + ")"
                )
                context.add_init_script(TAURI_IPC_MOCK)
                page = context.new_page()
                errors: list[str] = []
                page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
                page.on("pageerror", lambda err: errors.append(str(err)))
                page.goto(f"{base}/?desktop=1&window=mixer&project={stale.id}", wait_until="networkidle")
                page.wait_for_selector(".bdf-subwindow-mixer .mixer-panel.is-subwindow", timeout=8000)
                assert "BBBB current restore" in page.locator(".bdf-subwindow-mixer").inner_text()

                deadline = time.time() + 5
                persisted = {}
                while time.time() < deadline:
                    persisted = json.loads(state_path.read_text(encoding="utf-8"))
                    if persisted["subwindows"]["mixer"].get("project_id") == current.id:
                        break
                    time.sleep(0.1)
                assert persisted["subwindows"]["mixer"]["project_id"] == current.id
                assert persisted["subwindows"]["mixer"]["open"] is True
                assert not errors, json.dumps(errors)
                context.close()
            finally:
                browser.close()
                browser = None
    finally:
        if browser is not None:
            browser.close()
        server.terminate()
        try:
            server.wait(timeout=5)
        except subprocess.TimeoutExpired:
            server.kill()


DELAYED_PROJECT_SERVER = r"""
import asyncio
import sys

from bdf_studio.server import app as server_app

port, slow_project_id, fast_project_id = sys.argv[1:4]


@server_app.app.middleware("http")
async def delay_selected_project_reads(request, call_next):
    if request.method == "GET":
        if request.url.path == f"/api/projects/{slow_project_id}":
            await asyncio.sleep(0.9)
        elif request.url.path == f"/api/projects/{fast_project_id}":
            await asyncio.sleep(0.05)
    return await call_next(request)


server_app.run(["--host", "127.0.0.1", "--port", port])
"""


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_latest_project_switch_wins_over_slower_stale_subwindow_load(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    store = ProjectStore(tmp_path / "data" / "projects")
    initial = _save_project(store, "Race Initial", "AAAA race initial")
    slow = _save_project(store, "Race Slow", "BBBB slow stale")
    latest = _save_project(store, "Race Latest", "CCCC fast latest")
    script = tmp_path / "delayed_project_server.py"
    script.write_text(DELAYED_PROJECT_SERVER, encoding="utf-8")

    port = _free_port()
    base = f"http://127.0.0.1:{port}"
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(tmp_path / "data")
    env["BDF_STUDIO_PORT"] = str(port)
    env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
    server = subprocess.Popen(
        [sys.executable, str(script), str(port), slow.id, latest.id],
        cwd=ROOT,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    browser = None
    try:
        _wait_health(base)
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(
                headless=True,
                executable_path=str(chrome),
                args=["--no-sandbox", "--autoplay-policy=no-user-gesture-required", "--mute-audio"],
            )
            try:
                page = browser.new_page(viewport={"width": 980, "height": 580})
                page.goto(f"{base}/?window=mixer&project={initial.id}", wait_until="networkidle")
                page.wait_for_selector(".bdf-subwindow-mixer .mixer-panel.is-subwindow", timeout=8000)
                assert "AAAA race initial" in page.locator(".bdf-subwindow-mixer").inner_text()

                page.evaluate(
                    """([slowProject, latestProject]) => {
                      const channel = new BroadcastChannel('bdf-studio-sync')
                      channel.postMessage({ type: 'project_switch', projectId: slowProject })
                      channel.postMessage({ type: 'project_switch', projectId: latestProject })
                      channel.close()
                    }""",
                    [slow.id, latest.id],
                )
                page.wait_for_function(
                    """() => (document.querySelector('.bdf-subwindow-mixer')?.textContent || '').includes('CCCC fast latest')""",
                    timeout=5000,
                )
                page.wait_for_timeout(1400)
                mixer_text = page.locator(".bdf-subwindow-mixer").inner_text()
                assert "CCCC fast latest" in mixer_text
                assert "BBBB slow stale" not in mixer_text
                page.close()
            finally:
                browser.close()
                browser = None
    finally:
        if browser is not None:
            browser.close()
        server.terminate()
        try:
            server.wait(timeout=5)
        except subprocess.TimeoutExpired:
            server.kill()


ORDERED_REPORT_SERVER = r"""
import sys
import time

from bdf_studio.core.desktop_state import DesktopStateStore
from bdf_studio.server import app as server_app


class DelayedProjectSyncManager:
    def __init__(self, state_store: DesktopStateStore, slow_project_id: str = ""):
        self._state = state_store
        self._open_kinds: set[str] = set()
        self.slow_project_id = slow_project_id

    def capabilities(self):
        return {
            "desktop_mode": True,
            "backend": "tauri",
            "supports_subwindows": True,
            "frameless": True,
            "window_chrome": "frameless",
            "open_windows": sorted(self._open_kinds),
            "available_kinds": ["mixer", "video", "setup", "jobs"],
        }

    def open_window(self, kind: str, project_id: str | None = None):
        self._open_kinds.add(kind)
        self._state.record_subwindow_open(kind, open=True, project_id=project_id)
        self._state.flush()
        return {"ok": True, "kind": kind, "project_id": project_id}

    def close_window(self, kind: str):
        self._open_kinds.discard(kind)
        self._state.record_subwindow_open(kind, open=False)
        self._state.flush()
        return {"ok": True, "kind": kind}

    def record_window_project(self, kind: str, project_id: str | None):
        if project_id == self.slow_project_id:
            time.sleep(0.8)
        self._state.record_subwindow_open(kind, open=kind in self._open_kinds, project_id=project_id)
        self._state.flush()
        return {"ok": True, "kind": kind, "project_id": project_id}

    def set_title(self, title: str):
        return {"ok": True, "title": title}


base_url, state_path, project_id, port, slow_project_id = sys.argv[1:6]
manager = DelayedProjectSyncManager(
    DesktopStateStore(state_path, debounce_seconds=0),
    slow_project_id=slow_project_id,
)
manager.open_window("mixer", project_id=project_id)
server_app.set_desktop_window_manager(manager)
server_app.run(["--host", "127.0.0.1", "--port", port])
"""


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_latest_project_association_report_wins_over_slower_stale_post(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    store = ProjectStore(tmp_path / "data" / "projects")
    initial = _save_project(store, "Report Initial", "AAAA report initial")
    slow = _save_project(store, "Report Slow", "BBBB report slow")
    latest = _save_project(store, "Report Latest", "CCCC report latest")
    state_path = tmp_path / "data" / "desktop_state.json"
    script = tmp_path / "ordered_report_server.py"
    script.write_text(ORDERED_REPORT_SERVER, encoding="utf-8")

    port = _free_port()
    base = f"http://127.0.0.1:{port}"
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(tmp_path / "data")
    env["BDF_STUDIO_PORT"] = str(port)
    env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
    server = subprocess.Popen(
        [sys.executable, str(script), base, str(state_path), initial.id, str(port), slow.id],
        cwd=ROOT,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    browser = None
    try:
        _wait_health(base)
        deadline = time.time() + 5
        while time.time() < deadline:
            if state_path.exists() and json.loads(state_path.read_text(encoding="utf-8"))["subwindows"]["mixer"].get("project_id") == initial.id:
                break
            time.sleep(0.05)

        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(
                headless=True,
                executable_path=str(chrome),
                args=["--no-sandbox", "--autoplay-policy=no-user-gesture-required", "--mute-audio"],
            )
            try:
                page = browser.new_page(viewport={"width": 980, "height": 580})
                reported_projects: list[str] = []

                def capture_project_report(request):
                    if request.method != "POST" or "/api/desktop/windows/project" not in request.url:
                        return
                    try:
                        payload = request.post_data_json
                    except Exception:
                        payload = {}
                    if payload.get("project_id"):
                        reported_projects.append(payload["project_id"])

                page.on("request", capture_project_report)
                page.add_init_script(TAURI_IPC_MOCK)
                page.goto(f"{base}/?desktop=1&window=mixer&project={initial.id}", wait_until="networkidle")
                page.wait_for_selector(".bdf-subwindow-mixer .mixer-panel.is-subwindow", timeout=8000)
                assert "AAAA report initial" in page.locator(".bdf-subwindow-mixer").inner_text()

                def wait_for_report(project_id: str, timeout_seconds: float = 5) -> None:
                    deadline = time.time() + timeout_seconds
                    while time.time() < deadline:
                        if project_id in reported_projects:
                            return
                        page.wait_for_timeout(25)
                    raise AssertionError(f"project report was not emitted for {project_id}: {reported_projects}")

                page.evaluate(
                    """(projectId) => {
                      const channel = new BroadcastChannel('bdf-studio-sync')
                      channel.postMessage({ type: 'project_switch', projectId })
                      channel.close()
                    }""",
                    slow.id,
                )
                wait_for_report(slow.id)
                page.evaluate(
                    """(projectId) => {
                      const channel = new BroadcastChannel('bdf-studio-sync')
                      channel.postMessage({ type: 'project_switch', projectId })
                      channel.close()
                    }""",
                    latest.id,
                )
                page.wait_for_function(
                    """() => (document.querySelector('.bdf-subwindow-mixer')?.textContent || '').includes('CCCC report latest')""",
                    timeout=5000,
                )
                wait_for_report(latest.id)
                page.wait_for_timeout(1100)

                persisted = json.loads(state_path.read_text(encoding="utf-8"))
                assert persisted["subwindows"]["mixer"]["project_id"] == latest.id
                assert "CCCC report latest" in page.locator(".bdf-subwindow-mixer").inner_text()
                page.close()
            finally:
                browser.close()
                browser = None
    finally:
        if browser is not None:
            browser.close()
        server.terminate()
        try:
            server.wait(timeout=5)
        except subprocess.TimeoutExpired:
            server.kill()
