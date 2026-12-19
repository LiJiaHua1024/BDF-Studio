import json
import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import httpx
import pytest
from fastapi.testclient import TestClient

from bdf_studio import desktop
from bdf_studio.core.desktop_state import DesktopStateStore
from bdf_studio.core.models import Project, Track, TrackType
from bdf_studio.core.project_store import ProjectStore
from bdf_studio.server import app as server_app
from bdf_studio.server.events import EventBus
from tests.browser_utils import default_browser_executable

ROOT = Path(__file__).resolve().parent.parent


class _EventSlot:
    def __init__(self) -> None:
        self._handlers: list = []
        self._is_set = False

    def __iadd__(self, fn):
        self._handlers.append(fn)
        return self

    def fire(self, *args) -> None:
        self._is_set = True
        for fn in list(self._handlers):
            fn(*args)

    def is_set(self) -> bool:
        return self._is_set


class _FakeWebViewWindow:
    def __init__(self, **kwargs) -> None:
        self.kwargs = kwargs
        self.title = kwargs.get("title", "")
        self.url = kwargs.get("url", "")
        self.html = kwargs.get("html", "")
        self.events = SimpleNamespace(
            closed=_EventSlot(),
            closing=_EventSlot(),
            shown=_EventSlot(),
            moved=_EventSlot(),
            resized=_EventSlot(),
            maximized=_EventSlot(),
            restored=_EventSlot(),
            minimized=_EventSlot(),
        )
        self.x = kwargs.get("x")
        self.y = kwargs.get("y")
        self.width = kwargs.get("width")
        self.height = kwargs.get("height")
        self.native = None
        self.restored = 0
        self.shown = 0
        self.destroyed = 0
        self.minimize_calls = 0
        self.maximize_calls = 0
        self.minimized = bool(kwargs.get("minimized", False))
        self.maximized = bool(kwargs.get("maximized", False))
        self.loaded_urls: list[str] = []
        self.file_dialog_result = None
        self.file_dialog_call: dict | None = None
        self.evaluate_result = False
        self.evaluated_scripts: list[str] = []

    def restore(self) -> None:
        self.restored += 1
        self.minimized = False
        self.maximized = False

    def minimize(self) -> None:
        self.minimize_calls += 1
        self.minimized = True

    def maximize(self) -> None:
        self.maximize_calls += 1
        self.maximized = True
        self.minimized = False

    def show(self) -> None:
        self.shown += 1

    def destroy(self) -> None:
        self.destroyed += 1

    def load_url(self, url: str) -> None:
        self.url = url
        self.loaded_urls.append(url)

    def load_html(self, html: str) -> None:
        self.html = html

    def set_title(self, title: str) -> None:
        self.title = title

    def create_file_dialog(self, dialog_type, directory='', allow_multiple=False, save_filename='', file_types=()):
        self.file_dialog_call = {
            "dialog_type": dialog_type,
            "directory": directory,
            "allow_multiple": allow_multiple,
            "save_filename": save_filename,
            "file_types": file_types,
        }
        return self.file_dialog_result

    def evaluate_js(self, script: str):
        self.evaluated_scripts = getattr(self, "evaluated_scripts", []) + [script]
        return getattr(self, "evaluate_result", False)


class _FakeWebViewModule:
    def __init__(self) -> None:
        self.created: list[_FakeWebViewWindow] = []
        self.screens: list[dict[str, int]] = []

    def create_window(self, **kwargs) -> _FakeWebViewWindow:
        win = _FakeWebViewWindow(**kwargs)
        self.created.append(win)
        return win


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _wait_health(base: str) -> None:
    deadline = time.time() + 12
    while time.time() < deadline:
        try:
            if httpx.get(f"{base}/api/health", timeout=0.5).status_code == 200:
                return
        except Exception:
            time.sleep(0.1)
    raise RuntimeError("server did not start")


def test_desktop_window_manager_lifecycle_and_single_instance():
    fake_wv = _FakeWebViewModule()
    bus = EventBus()
    published: list[tuple[str, dict]] = []
    bus_orig_publish = bus.publish

    def record_publish(event_type: str, payload: dict):
        published.append((event_type, payload))
        return bus_orig_publish(event_type, payload)

    bus.publish = record_publish  # type: ignore[method-assign]
    manager = desktop.DesktopWindowManager("http://127.0.0.1:8787", bus, webview_module=fake_wv)

    main_win = fake_wv.create_window(title="BDF Studio", url="http://127.0.0.1:8787/?desktop=1")
    manager.attach_main_window(main_win)
    manager.set_title("BDF Studio — Demo")
    assert main_win.title == "BDF Studio — Demo"

    caps = manager.capabilities()
    assert caps["desktop_mode"] is True
    assert caps["supports_subwindows"] is True
    assert caps["open_windows"] == []

    first = manager.open_window("mixer", project_id="proj_1")
    assert first["created"] is True
    assert first["open_windows"] == ["mixer"]
    mixer_win = fake_wv.created[-1]
    assert mixer_win.url == "http://127.0.0.1:8787/?desktop=1&window=mixer&chrome=frameless&project=proj_1"

    again = manager.open_window("mixer", project_id="proj_1")
    assert again["created"] is False
    assert mixer_win.restored == 1
    assert len(fake_wv.created) == 2

    switched = manager.open_window("mixer", project_id="proj_2")
    assert switched["created"] is False
    assert mixer_win.loaded_urls == ["http://127.0.0.1:8787/?desktop=1&window=mixer&chrome=frameless&project=proj_2"]

    with pytest.raises(ValueError, match="unsupported subwindow"):
        manager.open_window("not-valid")

    mixer_win.events.closed.fire()
    assert manager.open_kinds() == []

    manager.open_window("setup")
    setup_win = fake_wv.created[-1]
    manager.open_window("jobs")
    jobs_win = fake_wv.created[-1]
    main_win.events.closed.fire()
    assert setup_win.destroyed == 1
    assert jobs_win.destroyed == 1
    assert manager.open_kinds() == []
    assert any(event_type == "desktop_windows" for event_type, _payload in published)


def test_failed_subwindow_close_preserves_manager_and_persisted_state(tmp_path):
    state_path = tmp_path / "desktop_state.json"
    state_store = DesktopStateStore(state_path, debounce_seconds=0)
    fake_wv = _FakeWebViewModule()
    manager = desktop.DesktopWindowManager(
        "http://127.0.0.1:8787",
        EventBus(),
        webview_module=fake_wv,
        state_store=state_store,
    )
    try:
        assert manager.open_window("mixer", project_id="proj_1")["created"] is True
        child = fake_wv.created[-1]
        working_destroy = child.destroy

        def failing_destroy():
            raise RuntimeError("native destroy unavailable")

        child.destroy = failing_destroy
        failed = manager.close_window("mixer")
        assert failed["ok"] is False
        assert failed["closed"] is False
        assert "native destroy unavailable" in failed["error"]
        assert manager.open_kinds() == ["mixer"]
        assert child.destroyed == 0
        payload = json.loads(state_path.read_text(encoding="utf-8"))
        assert payload["subwindows"]["mixer"]["open"] is True

        child.destroy = working_destroy
        closed = manager.close_window("mixer")
        assert closed["ok"] is True
        assert closed["closed"] is True
        assert child.destroyed == 1
        assert manager.open_kinds() == []
        payload = json.loads(state_path.read_text(encoding="utf-8"))
        assert payload["subwindows"]["mixer"]["open"] is False
    finally:
        state_store.close()


def test_project_association_sync_cannot_resurrect_closing_subwindow(tmp_path):
    state_path = tmp_path / "desktop_state.json"
    state_store = DesktopStateStore(state_path, debounce_seconds=0)
    fake_wv = _FakeWebViewModule()
    manager = desktop.DesktopWindowManager(
        "http://127.0.0.1:8787",
        EventBus(),
        webview_module=fake_wv,
        state_store=state_store,
    )
    close_reached_destroy = threading.Event()
    close_results: list[dict] = []
    close_threads: list[threading.Thread] = []
    try:
        assert manager.open_window("mixer", project_id="proj_1")["created"] is True
        child = fake_wv.created[-1]
        working_destroy = child.destroy

        def signaling_destroy():
            close_reached_destroy.set()
            working_destroy()

        child.destroy = signaling_destroy
        real_record_open = state_store.record_subwindow_open

        def racing_record_open(kind, open, *, project_id=None):
            if open is True and project_id == "proj_2" and not close_threads:
                def close_window():
                    close_results.append(manager.close_window(kind))

                thread = threading.Thread(target=close_window)
                close_threads.append(thread)
                thread.start()
                close_reached_destroy.wait(0.5)
                if close_reached_destroy.is_set():
                    thread.join(timeout=1)
            return real_record_open(kind, open, project_id=project_id)

        state_store.record_subwindow_open = racing_record_open  # type: ignore[method-assign]
        synced = manager.record_window_project("mixer", "proj_2")
        for thread in close_threads:
            thread.join(timeout=2)
            assert not thread.is_alive()

        assert synced["ok"] is True
        assert close_results and close_results[0]["ok"] is True
        assert close_results[0]["closed"] is True
        assert manager.open_kinds() == []
        payload = json.loads(state_path.read_text(encoding="utf-8"))
        assert payload["subwindows"]["mixer"]["open"] is False
    finally:
        state_store.close()


def test_frameless_window_manager_chrome_contract_and_current_window_controls():
    fake_wv = _FakeWebViewModule()
    manager = desktop.DesktopWindowManager(
        "http://127.0.0.1:8787", EventBus(), webview_module=fake_wv, frameless=True
    )

    caps = manager.capabilities()
    assert caps["frameless"] is True
    assert caps["window_chrome"] == "frameless"
    assert manager.main_window_url() == "http://127.0.0.1:8787/?desktop=1&chrome=frameless"
    assert manager.subwindow_url("mixer") == "http://127.0.0.1:8787/?desktop=1&window=mixer&chrome=frameless"

    opened = manager.open_window("mixer", project_id="proj_1")
    assert opened["created"] is True
    child = fake_wv.created[-1]
    assert child.kwargs["frameless"] is True
    assert child.kwargs["easy_drag"] is False
    assert "chrome=frameless" in child.url

    bridge = child.kwargs["js_api"]
    state = bridge.current_window_state()
    assert state == {"ok": True, "minimized": False, "maximized": False, "frameless": True}

    minimized = bridge.minimize_current_window()
    assert child.minimize_calls == 1
    assert minimized["ok"] is True
    assert minimized["minimized"] is True

    child.minimized = False
    maximized = bridge.toggle_maximize_current_window()
    assert child.maximize_calls == 1
    assert maximized["ok"] is True
    assert maximized["maximized"] is True

    restored = bridge.toggle_maximize_current_window()
    assert child.restored == 1
    assert restored["ok"] is True
    assert restored["maximized"] is False

    closed = bridge.close_current_window()
    assert closed["ok"] is True
    assert child.destroyed == 1


def test_native_frame_fallback_chrome_contract():
    fake_wv = _FakeWebViewModule()
    manager = desktop.DesktopWindowManager(
        "http://127.0.0.1:8787", EventBus(), webview_module=fake_wv, frameless=False
    )

    caps = manager.capabilities()
    assert caps["frameless"] is False
    assert caps["window_chrome"] == "native"
    assert manager.main_window_url() == "http://127.0.0.1:8787/?desktop=1&chrome=native"
    assert manager.subwindow_url("setup") == "http://127.0.0.1:8787/?desktop=1&window=setup&chrome=native"

    manager.open_window("setup")
    child = fake_wv.created[-1]
    assert child.kwargs["frameless"] is False
    assert child.kwargs["easy_drag"] is False
    assert "chrome=native" in child.url


def test_frameless_chrome_preference_defaults_on_and_honors_native_overrides():
    assert desktop.frameless_chrome_enabled(native_frame=False, environ={}) is True
    assert desktop.frameless_chrome_enabled(native_frame=True, environ={}) is False
    assert desktop.frameless_chrome_enabled(native_frame=False, environ={"BDF_STUDIO_NATIVE_FRAME": "1"}) is False
    assert desktop.frameless_chrome_enabled(native_frame=False, environ={"BDF_STUDIO_NATIVE_FRAME": "0"}) is True




def test_restore_subwindows_preference_defaults_on_and_honors_opt_outs():
    assert desktop.restore_subwindows_enabled(disabled=False, environ={}) is True
    assert desktop.restore_subwindows_enabled(disabled=True, environ={}) is False
    assert desktop.restore_subwindows_enabled(disabled=False, environ={"BDF_STUDIO_RESTORE_SUBWINDOWS": "0"}) is False
    assert desktop.restore_subwindows_enabled(disabled=False, environ={"BDF_STUDIO_RESTORE_SUBWINDOWS": "false"}) is False
    assert desktop.restore_subwindows_enabled(disabled=False, environ={"BDF_STUDIO_RESTORE_SUBWINDOWS": "1"}) is True


def test_restore_open_subwindows_skips_after_shutdown_begins(tmp_path):
    state_path = tmp_path / "desktop_state.json"
    store = DesktopStateStore(state_path, debounce_seconds=0)
    store.record_subwindow_open("mixer", True, project_id="proj_shutdown")
    manager = desktop.DesktopWindowManager(
        "http://127.0.0.1:8787",
        EventBus(),
        webview_module=_FakeWebViewModule(),
        state_store=store,
    )
    manager.close_all_subwindows(shutdown=True)
    assert manager.restore_open_subwindows() == []
    assert manager.open_kinds() == []


def test_desktop_window_state_events_preserve_normal_geometry_and_shutdown_open_state(tmp_path):
    state_path = tmp_path / "desktop_state.json"
    store = DesktopStateStore(state_path, debounce_seconds=0)
    fake_wv = _FakeWebViewModule()
    fake_wv.screens = [{"x": 0, "y": 0, "width": 1920, "height": 1080}]
    manager = desktop.DesktopWindowManager(
        "http://127.0.0.1:8787",
        EventBus(),
        webview_module=fake_wv,
        state_store=store,
        screens_provider=lambda: fake_wv.screens,
    )

    assert manager.open_window("mixer", project_id="proj_1")["created"] is True
    child = fake_wv.created[-1]
    child.x = 120
    child.y = 90
    child.width = 980
    child.height = 560
    child.events.shown.fire()
    payload = json.loads(state_path.read_text(encoding="utf-8"))
    assert payload["subwindows"]["mixer"]["x"] == 120
    assert payload["subwindows"]["mixer"]["open"] is True
    assert payload["subwindows"]["mixer"]["project_id"] == "proj_1"

    child.events.moved.fire(140, 150)
    child.events.resized.fire(1000, 600)
    payload = json.loads(state_path.read_text(encoding="utf-8"))
    assert payload["subwindows"]["mixer"]["x"] == 140
    assert payload["subwindows"]["mixer"]["y"] == 150
    assert payload["subwindows"]["mixer"]["width"] == 1000
    assert payload["subwindows"]["mixer"]["height"] == 600

    child.native = SimpleNamespace(WindowState="Maximized")
    child.events.resized.fire(1920, 1080)
    child.events.maximized.fire()
    assert child.maximized is True
    payload = json.loads(state_path.read_text(encoding="utf-8"))
    assert payload["subwindows"]["mixer"]["width"] == 1000
    assert payload["subwindows"]["mixer"]["height"] == 600
    assert payload["subwindows"]["mixer"]["maximized"] is True

    child.native = SimpleNamespace(WindowState="Minimized")
    child.events.minimized.fire()
    assert child.minimized is True
    child.events.moved.fire(-32000, -32000)
    child.events.resized.fire(160, 28)
    payload = json.loads(state_path.read_text(encoding="utf-8"))
    assert payload["subwindows"]["mixer"]["x"] == 140
    assert payload["subwindows"]["mixer"]["width"] == 1000
    child.native = None
    child.events.moved.fire(-32000, -32000)
    child.events.resized.fire(160, 28)
    payload = json.loads(state_path.read_text(encoding="utf-8"))
    assert payload["subwindows"]["mixer"]["x"] == 140
    assert payload["subwindows"]["mixer"]["width"] == 1000
    child.native = SimpleNamespace(WindowState="Normal")
    child.events.restored.fire()
    assert child.minimized is False
    assert child.maximized is False
    payload = json.loads(state_path.read_text(encoding="utf-8"))
    assert payload["subwindows"]["mixer"]["maximized"] is False
    assert payload["subwindows"]["mixer"]["width"] == 1000

    child.events.closing.fire()
    payload = json.loads(state_path.read_text(encoding="utf-8"))
    assert payload["subwindows"]["mixer"]["open"] is False
    assert manager.open_kinds() == ["mixer"]
    child.events.closed.fire()
    payload = json.loads(state_path.read_text(encoding="utf-8"))
    assert payload["subwindows"]["mixer"]["open"] is False

    assert manager.open_window("mixer", project_id="proj_1")["created"] is True
    reopened = fake_wv.created[-1]
    assert reopened.kwargs["x"] == 140
    assert reopened.kwargs["y"] == 150
    assert reopened.kwargs["width"] == 1000
    assert reopened.kwargs["height"] == 600

    manager.close_window("mixer")
    payload = json.loads(state_path.read_text(encoding="utf-8"))
    assert payload["subwindows"]["mixer"]["open"] is False
    assert manager.open_window("mixer", project_id="proj_1")["created"] is True

    manager.close_all_subwindows(shutdown=True)
    payload = json.loads(state_path.read_text(encoding="utf-8"))
    assert payload["subwindows"]["mixer"]["open"] is True


def test_child_geometry_capture_catches_os_cascade_even_if_shown_event_was_missed(tmp_path):
    class CascadingWebView(_FakeWebViewModule):
        def create_window(self, **kwargs):
            window = super().create_window(**kwargs)
            if kwargs.get("x") is None:
                window.x = 37
                window.y = 43
            return window

    state_path = tmp_path / "desktop_state.json"
    store = DesktopStateStore(state_path, debounce_seconds=0)
    fake_wv = CascadingWebView()
    fake_wv.screens = [{"x": 0, "y": 0, "width": 1920, "height": 1080}]
    manager = desktop.DesktopWindowManager(
        "http://127.0.0.1:8787",
        EventBus(),
        webview_module=fake_wv,
        state_store=store,
        screens_provider=lambda: fake_wv.screens,
    )
    assert manager.open_window("setup")["created"] is True
    deadline = time.time() + 2
    while time.time() < deadline:
        if state_path.exists():
            payload = json.loads(state_path.read_text(encoding="utf-8"))
            if payload.get("subwindows", {}).get("setup", {}).get("x") == 37:
                break
        time.sleep(0.01)
    payload = json.loads(state_path.read_text(encoding="utf-8"))
    assert payload["subwindows"]["setup"]["x"] == 37
    assert payload["subwindows"]["setup"]["y"] == 43
    assert payload["subwindows"]["setup"]["width"] == 560


def test_navigation_restores_subwindows_only_after_health_and_main_navigation():
    fake_window = _FakeWebViewWindow()
    events: list[str] = []
    original_load = fake_window.load_url

    def record_load(url: str) -> None:
        events.append("load")
        original_load(url)

    fake_window.load_url = record_load  # type: ignore[method-assign]
    dead_thread = SimpleNamespace(is_alive=lambda: True)
    with patch.object(desktop, "_wait_server_ready", side_effect=lambda *_args, **_kwargs: events.append("health")):
        desktop._navigate_to_app_when_ready(
            fake_window,
            "http://127.0.0.1:8899/?desktop=1&chrome=frameless",
            dead_thread,
            "http://127.0.0.1:8899",
            "data/logs/bdf-studio.log",
            on_ready=lambda: events.append("restore"),
        )
    assert events == ["health", "load", "restore"]


def test_webview_start_kwargs_pass_desktop_icon_only_when_supported():
    icon = desktop.desktop_icon_path()
    assert icon is not None

    class _IconAwareWebView:
        def start(self, debug=False, icon=None):
            pass

    class _LegacyWebView:
        def start(self, debug=False):
            pass

    aware = desktop._webview_start_kwargs(_IconAwareWebView, debug=True, icon_path=icon)
    assert aware == {"debug": True, "icon": str(icon)}
    legacy = desktop._webview_start_kwargs(_LegacyWebView, debug=False, icon_path=icon)
    assert legacy == {"debug": False}


def test_desktop_icon_resources_exist_and_have_valid_container_magic():
    icons = ROOT / "bdf_studio" / "resources" / "icons"
    svg = icons / "bdf-studio-icon.svg"
    png = icons / "bdf-studio-icon.png"
    ico = icons / "bdf-studio-icon.ico"
    assert svg.exists()
    assert png.exists()
    assert ico.exists()
    assert "<svg" in svg.read_text(encoding="utf-8")
    assert png.read_bytes().startswith(b"\x89PNG\r\n\x1a\n")
    ico_bytes = ico.read_bytes()
    assert ico_bytes[:4] == b"\x00\x00\x01\x00"
    assert int.from_bytes(ico_bytes[4:6], "little") >= 3


def test_desktop_main_window_creation_honors_frameless_default_and_native_fallback(tmp_path, monkeypatch):
    monkeypatch.setenv("BDF_STUDIO_DATA_DIR", str(tmp_path / "data"))

    class _StartWebView(_FakeWebViewModule):
        def __init__(self) -> None:
            super().__init__()
            self.start_calls: list[dict] = []

        def start(self, debug=False, icon=None):
            self.start_calls.append({"debug": debug, "icon": icon})

    class _FakeUvicornServer:
        def __init__(self, _config) -> None:
            self.should_exit = False

        def run(self) -> None:
            return

    def run_main(fake_wv: _StartWebView, argv: list[str]) -> None:
        with (
            patch.object(desktop, "_has_graphical_display", return_value=True),
            patch.object(desktop, "_load_webview", return_value=fake_wv),
            patch.object(desktop, "_resolve_listen_port", return_value=8899),
            patch.object(desktop, "_wait_server_ready", return_value=None),
            patch.object(desktop, "write_loopback_discovery", return_value=None),
            patch.object(desktop, "clear_loopback_discovery", return_value=None),
            patch.object(desktop.uvicorn, "Server", _FakeUvicornServer),
        ):
            assert desktop.main(argv) == 0

    frameless_wv = _StartWebView()
    run_main(frameless_wv, ["--port", "8899"])
    frameless_main = frameless_wv.created[0]
    assert frameless_main.kwargs["frameless"] is True
    assert frameless_main.kwargs["easy_drag"] is False
    assert "正在初始化本地引擎与界面" in frameless_main.kwargs["html"]
    assert frameless_main.loaded_urls == ["http://127.0.0.1:8899/?desktop=1&chrome=frameless"]
    assert Path(frameless_wv.start_calls[0]["icon"]).name in {"bdf-studio-icon.png", "bdf-studio-icon.ico"}

    native_wv = _StartWebView()
    run_main(native_wv, ["--port", "8899", "--native-frame"])
    native_main = native_wv.created[0]
    assert native_main.kwargs["frameless"] is False
    assert native_main.kwargs["easy_drag"] is False
    assert native_main.loaded_urls == ["http://127.0.0.1:8899/?desktop=1&chrome=native"]






def test_manager_creation_geometry_centers_saved_window_after_monitor_removal(tmp_path):
    state_path = tmp_path / "desktop_state.json"
    state_path.write_text(
        json.dumps(
            {
                "version": 1,
                "restore_subwindows": True,
                "main": {"x": 2600, "y": 80, "width": 1500, "height": 850, "maximized": True},
                "subwindows": {},
            }
        ),
        encoding="utf-8",
    )
    store = DesktopStateStore(state_path, debounce_seconds=0)
    manager = desktop.DesktopWindowManager(
        "http://127.0.0.1:8787",
        EventBus(),
        webview_module=_FakeWebViewModule(),
        state_store=store,
        screens_provider=lambda: [{"x": 0, "y": 0, "width": 1920, "height": 1080}],
    )
    geometry = manager.creation_geometry(
        "main", default_width=1440, default_height=900, min_width=1060, min_height=680
    )
    assert geometry == {"x": 210, "y": 115, "width": 1500, "height": 850, "maximized": True}


def test_desktop_main_restores_saved_geometry_and_open_subwindows_after_navigation(tmp_path, monkeypatch):
    monkeypatch.setenv("BDF_STUDIO_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("BDF_STUDIO_RESTORE_SUBWINDOWS", raising=False)
    monkeypatch.delenv("BDF_STUDIO_RESTORE_SUBWINDOWS", raising=False)
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True)
    project_id = "工程 proj 1"
    (data_dir / "desktop_state.json").write_text(
        json.dumps(
            {
                "version": 1,
                "restore_subwindows": True,
                "main": {"x": 120, "y": 80, "width": 1500, "height": 850, "maximized": True},
                "subwindows": {
                    "mixer": {
                        "x": -1200,
                        "y": -80,
                        "width": 1000,
                        "height": 600,
                        "maximized": False,
                        "open": True,
                        "project_id": project_id,
                    }
                },
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    class _StartWebView(_FakeWebViewModule):
        def start(self, debug=False, icon=None):
            pass

    class _FakeUvicornServer:
        def __init__(self, _config) -> None:
            self.should_exit = False

        def run(self) -> None:
            return

    def run_main(fake_wv: _StartWebView, argv: list[str]) -> None:
        fake_wv.screens = [
            {"x": 0, "y": 0, "width": 1920, "height": 1080},
            {"x": -1280, "y": -120, "width": 1280, "height": 1024},
        ]
        with (
            patch.object(desktop, "_has_graphical_display", return_value=True),
            patch.object(desktop, "_load_webview", return_value=fake_wv),
            patch.object(desktop, "_resolve_listen_port", return_value=8899),
            patch.object(desktop, "_wait_server_ready", return_value=None),
            patch.object(desktop, "write_loopback_discovery", return_value=None),
            patch.object(desktop, "clear_loopback_discovery", return_value=None),
            patch.object(desktop.uvicorn, "Server", _FakeUvicornServer),
        ):
            assert desktop.main(argv) == 0

    restored_wv = _StartWebView()
    run_main(restored_wv, ["--port", "8899"])
    assert len(restored_wv.created) == 2
    main_window = restored_wv.created[0]
    assert main_window.kwargs["x"] == 120
    assert main_window.kwargs["y"] == 80
    assert main_window.kwargs["width"] == 1500
    assert main_window.kwargs["height"] == 850
    assert main_window.kwargs["maximized"] is True
    assert main_window.loaded_urls == ["http://127.0.0.1:8899/?desktop=1&chrome=frameless"]

    mixer_window = restored_wv.created[1]
    assert mixer_window.kwargs["x"] == -1200
    assert mixer_window.kwargs["y"] == -80
    assert mixer_window.kwargs["width"] == 1000
    assert mixer_window.kwargs["height"] == 600
    assert mixer_window.kwargs["maximized"] is False
    assert f"project={desktop.quote(project_id)}" in mixer_window.url
    assert mixer_window.destroyed == 1

    payload = json.loads((data_dir / "desktop_state.json").read_text(encoding="utf-8"))
    assert payload["subwindows"]["mixer"]["open"] is True
    assert payload["subwindows"]["mixer"]["project_id"] == project_id

    opt_out_wv = _StartWebView()
    run_main(opt_out_wv, ["--port", "8899", "--no-restore-subwindows"])
    assert len(opt_out_wv.created) == 1


def test_desktop_main_prewindow_startup_failure_stays_visible_with_log_path(tmp_path, monkeypatch):
    monkeypatch.setenv("BDF_STUDIO_DATA_DIR", str(tmp_path / "data"))

    class _ImmediateStartWebView(_FakeWebViewModule):
        def start(self, debug=False, icon=None):
            pass

    fake_wv = _ImmediateStartWebView()
    with (
        patch.object(desktop, "_has_graphical_display", return_value=True),
        patch.object(desktop, "_load_webview", return_value=fake_wv),
        patch.object(desktop, "_resolve_listen_port", side_effect=OSError("strict port <busy>")),
        patch.object(desktop, "write_loopback_discovery", return_value=None),
        patch.object(desktop, "clear_loopback_discovery", return_value=None),
    ):
        assert desktop.main(["--host", "127.0.0.1", "--port", "8899", "--strict-port"]) == 0

    main_window = fake_wv.created[0]
    assert "初始化失败" in main_window.kwargs["html"]
    assert "strict port &lt;busy&gt;" in main_window.kwargs["html"]
    assert "bdf-studio.log" in main_window.kwargs["html"]
    assert main_window.loaded_urls == []
    log_text = (tmp_path / "data" / "logs" / "bdf-studio.log").read_text(encoding="utf-8")
    assert "failed before the main window opened" in log_text
    assert "strict port <busy>" in log_text


def test_desktop_main_splash_navigates_after_real_uvicorn_health(tmp_path, monkeypatch):
    monkeypatch.setenv("BDF_STUDIO_DATA_DIR", str(tmp_path / "data"))
    port = _free_port()

    class _BlockingWebView(_FakeWebViewModule):
        def __init__(self) -> None:
            super().__init__()
            self.start_calls: list[dict] = []

        def start(self, debug=False, icon=None):
            self.start_calls.append({"debug": debug, "icon": icon})
            deadline = time.time() + 5
            while time.time() < deadline:
                if self.created and self.created[0].loaded_urls:
                    return
                time.sleep(0.02)
            raise RuntimeError("fake desktop window was not navigated after backend health")

    fake_wv = _BlockingWebView()
    with (
        patch.object(desktop, "_has_graphical_display", return_value=True),
        patch.object(desktop, "_load_webview", return_value=fake_wv),
    ):
        assert desktop.main(["--host", "127.0.0.1", "--port", str(port), "--strict-port"]) == 0

    main_window = fake_wv.created[0]
    app_url = f"http://127.0.0.1:{port}/?desktop=1&chrome=frameless"
    assert "正在初始化本地引擎与界面" in main_window.kwargs["html"]
    assert main_window.loaded_urls == [app_url]
    log_path = tmp_path / "data" / "logs" / "bdf-studio.log"
    assert log_path.exists()
    log_text = log_path.read_text(encoding="utf-8")
    assert "BDF Studio desktop launcher starting" in log_text
    assert "Desktop backend healthy; navigated main window" in log_text


def test_splash_and_startup_error_pages_have_desktop_chrome_escape_hatch():
    splash = desktop.desktop_splash_html()
    assert "正在初始化本地引擎与界面" in splash
    assert "pywebview-drag-region" in splash
    assert "close_current_window" in splash
    assert "<svg" in splash

    fake_window = _FakeWebViewWindow()
    dead_thread = SimpleNamespace(is_alive=lambda: False)
    with patch.object(desktop, "_wait_server_ready", side_effect=RuntimeError("backend <boom>")):
        desktop._navigate_to_app_when_ready(
            fake_window,
            "http://127.0.0.1:8899/?desktop=1&chrome=frameless",
            dead_thread,
            "http://127.0.0.1:8899",
            "data/logs/bdf-studio.log",
        )
    assert "初始化失败" in fake_window.html
    assert "backend &lt;boom&gt;" in fake_window.html
    assert "data/logs/bdf-studio.log" in fake_window.html
    assert fake_window.loaded_urls == []


def test_navigation_waits_for_initial_splash_document_before_loading_app():
    fake_window = _FakeWebViewWindow()

    class _LoadedEvent:
        def __init__(self) -> None:
            self.timeout = None

        def wait(self, timeout):
            self.timeout = timeout
            assert fake_window.loaded_urls == []
            return True

    loaded_event = _LoadedEvent()
    fake_window.events = SimpleNamespace(loaded=loaded_event)
    sleeps: list[float] = []
    dead_thread = SimpleNamespace(is_alive=lambda: True)
    with (
        patch.object(desktop, "_wait_server_ready", return_value=None),
        patch.object(desktop.time, "sleep", side_effect=lambda seconds: sleeps.append(seconds)),
    ):
        desktop._navigate_to_app_when_ready(
            fake_window,
            "http://127.0.0.1:8899/?desktop=1&chrome=frameless",
            dead_thread,
            "http://127.0.0.1:8899",
            "data/logs/bdf-studio.log",
        )
    assert loaded_event.timeout == 4.0
    assert sleeps == [0.12]
    assert fake_window.loaded_urls == ["http://127.0.0.1:8899/?desktop=1&chrome=frameless"]


def test_desktop_main_web_and_missing_webview_fallback(tmp_path, monkeypatch):
    monkeypatch.setenv("BDF_STUDIO_DATA_DIR", str(tmp_path / "data"))
    with patch.object(server_app, "run") as run_server:
        assert desktop.main(["--web", "--host", "127.0.0.1", "--port", "8899"]) == 0
    run_server.assert_called_once_with(["--host", "127.0.0.1", "--port", "8899"])

    with (
        patch.object(desktop, "_has_graphical_display", return_value=True),
        patch.object(desktop, "_load_webview", return_value=None),
        patch.object(server_app, "run") as run_server,
    ):
        assert desktop.main(["--port", "8899", "--open-browser"]) == 0
    run_server.assert_called_once_with(["--host", "127.0.0.1", "--port", "8899", "--open-browser"])


def test_desktop_http_api_routes_without_and_with_manager():
    server_app.set_desktop_window_manager(None)
    try:
        with TestClient(server_app.app) as client:
            caps = client.get("/api/desktop/capabilities")
            assert caps.status_code == 200
            assert caps.json()["desktop_mode"] is False
            assert caps.json()["supports_subwindows"] is False

            blocked = client.post("/api/desktop/windows/open", json={"kind": "mixer"})
            assert blocked.status_code == 503

        fake_wv = _FakeWebViewModule()
        manager = desktop.DesktopWindowManager("http://127.0.0.1:8787", server_app.event_bus, webview_module=fake_wv)
        server_app.set_desktop_window_manager(manager)
        with TestClient(server_app.app) as client:
            caps = client.get("/api/desktop/capabilities").json()
            assert caps["desktop_mode"] is True
            assert caps["supports_subwindows"] is True

            opened = client.post("/api/desktop/windows/open", json={"kind": "mixer", "project_id": "p1"})
            assert opened.status_code == 200
            assert opened.json()["open_windows"] == ["mixer"]

            invalid = client.post("/api/desktop/windows/open", json={"kind": "unknown"})
            assert invalid.status_code == 422

            titled = client.post("/api/desktop/title", json={"title": "BDF Studio — Song"})
            assert titled.status_code == 200

            closed = client.post("/api/desktop/windows/close", json={"kind": "mixer"})
            assert closed.status_code == 200
            assert closed.json()["open_windows"] == []
    finally:
        server_app.set_desktop_window_manager(None)


def test_desktop_window_project_association_sync_persists_without_navigation(tmp_path):
    state_path = tmp_path / "desktop_state.json"
    state_store = DesktopStateStore(state_path, debounce_seconds=0)
    fake_wv = _FakeWebViewModule()
    manager = desktop.DesktopWindowManager(
        "http://127.0.0.1:8787",
        server_app.event_bus,
        webview_module=fake_wv,
        state_store=state_store,
    )
    server_app.set_desktop_window_manager(manager)
    try:
        with TestClient(server_app.app) as client:
            opened = client.post("/api/desktop/windows/open", json={"kind": "mixer", "project_id": "proj_1"})
            assert opened.status_code == 200
            child = fake_wv.created[-1]
            assert "project=proj_1" in child.url

            synced = client.post("/api/desktop/windows/project", json={"kind": "mixer", "project_id": "proj_2"})
            assert synced.status_code == 200
            assert synced.json()["updated"] is True
            assert child.loaded_urls == []
            assert manager._subwindow_urls["mixer"].endswith("project=proj_2")
            assert state_store.window_state("mixer")["open"] is True
            assert state_store.window_state("mixer")["project_id"] == "proj_2"

            invalid = client.post("/api/desktop/windows/project", json={"kind": "unknown", "project_id": "proj_2"})
            assert invalid.status_code == 422
    finally:
        server_app.set_desktop_window_manager(None)
        state_store.close()


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_desktop_subwindow_routes_and_live_mixer_sync_e2e(tmp_path: Path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    store = ProjectStore(tmp_path / "data" / "projects")
    project = Project(title="Desktop Subwindow QA")
    track = Track(name="Lead Vocal", type=TrackType.VOCAL, mute=False)
    project.add_track(track)
    store.save(project)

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
    try:
        _wait_health(base)
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(
                headless=True,
                executable_path=str(chrome),
                args=["--no-sandbox", "--autoplay-policy=no-user-gesture-required"],
            )
            page = browser.new_page(viewport={"width": 980, "height": 580})
            errors: list[str] = []
            page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
            page.on("pageerror", lambda err: errors.append(str(err)))

            # Standalone Setup sub-window
            page.goto(f"{base}/?desktop=1&window=setup", wait_until="networkidle")
            page.wait_for_selector(".oa-subwindow-setup #inspector-system", timeout=8000)
            assert page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth") == 0

            # Standalone Jobs sub-window
            page.goto(f"{base}/?desktop=1&window=jobs&project={project.id}", wait_until="networkidle")
            page.wait_for_selector(".oa-subwindow-jobs #inspector-jobs", timeout=8000)

            # Standalone Mixer sub-window edits persist back to backend project
            page.goto(f"{base}/?desktop=1&window=mixer&project={project.id}", wait_until="networkidle")
            page.wait_for_selector(".oa-subwindow-mixer .mixer-panel.is-subwindow", timeout=8000)
            assert page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth") == 0
            mute_btn = page.locator(f".mixer-strip[data-track-id='{track.id}'] button", has_text="M").first
            mute_btn.click()

            deadline = time.time() + 5
            saved = None
            while time.time() < deadline:
                saved = httpx.get(f"{base}/api/projects/{project.id}").json()
                if saved["tracks"][0]["mute"] is True:
                    break
                time.sleep(0.1)
            assert saved is not None and saved["tracks"][0]["mute"] is True

            assert not errors, json.dumps(errors)
            browser.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=5)
        except subprocess.TimeoutExpired:
            server.kill()


def test_windows_dark_titlebar_dwm_attributes_and_hook():
    import ctypes

    fake_handle = SimpleNamespace(ToInt64=lambda: 0x12345)
    win = SimpleNamespace(native=SimpleNamespace(Handle=fake_handle), events=SimpleNamespace(shown=_EventSlot()))

    # On non-Windows hosts without force=True it is a safe no-op returning False.
    if os.name != "nt":
        assert desktop._apply_windows_dark_titlebar(win) is False

    dwm_calls: list[tuple[int, int, int, int]] = []
    pos_calls: list[tuple[int, int]] = []

    class _FakeDwmapi:
        def __init__(self, *, fail_attr20: bool = False) -> None:
            self.fail_attr20 = fail_attr20

        def DwmSetWindowAttribute(self, hwnd_arg, attr_arg, val_ref, size_arg):
            attr = int(attr_arg.value)
            raw_val = ctypes.cast(val_ref, ctypes.POINTER(ctypes.c_uint32)).contents.value
            dwm_calls.append((int(hwnd_arg.value), attr, int(raw_val), int(size_arg.value)))
            if self.fail_attr20 and attr == desktop._DWMWA_USE_IMMERSIVE_DARK_MODE:
                return 1
            return 0

    class _FakeUser32:
        def SetWindowPos(self, hwnd_arg, _after, _x, _y, _cx, _cy, flags_arg):
            pos_calls.append((int(hwnd_arg.value), int(flags_arg.value)))
            return 1

    assert desktop._apply_windows_dark_titlebar(
        win, dwmapi=_FakeDwmapi(), user32=_FakeUser32(), force=True
    ) is True
    assert [(attr, val) for _hwnd, attr, val, _sz in dwm_calls] == [
        (desktop._DWMWA_USE_IMMERSIVE_DARK_MODE, 1),
        (desktop._DWMWA_CAPTION_COLOR, desktop._DARK_CAPTION_COLORREF),
        (desktop._DWMWA_TEXT_COLOR, desktop._DARK_TEXT_COLORREF),
        (desktop._DWMWA_BORDER_COLOR, desktop._DARK_BORDER_COLORREF),
    ]
    assert dwm_calls[0][0] == 0x12345
    assert pos_calls == [(0x12345, desktop._SWP_FRAMECHANGED_FLAGS)]

    # Falls back cleanly to pre-20H1 attribute 19 if attribute 20 returns nonzero HRESULT.
    dwm_calls.clear()
    pos_calls.clear()
    assert desktop._apply_windows_dark_titlebar(
        win, dwmapi=_FakeDwmapi(fail_attr20=True), user32=_FakeUser32(), force=True
    ) is True
    assert [attr for _hwnd, attr, _val, _sz in dwm_calls[:2]] == [
        desktop._DWMWA_USE_IMMERSIVE_DARK_MODE,
        desktop._DWMWA_USE_IMMERSIVE_DARK_MODE_PRE_20H1,
    ]

    # Hooks shown slot cleanly without crashing on headless / missing native handle.
    fake_wv = _FakeWebViewModule()
    manager = desktop.DesktopWindowManager("http://127.0.0.1:8787", EventBus(), webview_module=fake_wv)
    main_win = fake_wv.create_window(title="BDF Studio", url="http://127.0.0.1:8787/?desktop=1")
    manager.attach_main_window(main_win)
    manager.open_window("setup")
    child_win = fake_wv.created[-1]
    assert len(main_win.events.shown._handlers) == 1
    assert len(child_win.events.shown._handlers) == 1
    main_win.events.shown.fire()
    child_win.events.shown.fire()


def test_native_file_dialog_bridge_and_manager_arguments():
    fake_wv = _FakeWebViewModule()
    manager = desktop.DesktopWindowManager("http://127.0.0.1:8787", EventBus(), webview_module=fake_wv)
    main_win = fake_wv.create_window(title="BDF Studio", url="http://127.0.0.1:8787/?desktop=1")
    manager.attach_main_window(main_win)

    main_win.file_dialog_result = ("/music/in.mid",)
    result = manager.open_file_dialog({
        "file_types": ["MIDI files (*.mid;*.midi)", "bad\nfilter (*.bad)"],
        "allow_multiple": False,
        "directory": "/music",
    })
    assert result["ok"] is True and result["canceled"] is False
    assert result["paths"] == ["/music/in.mid"]
    assert main_win.file_dialog_call == {
        "dialog_type": 10,
        "directory": "/music",
        "allow_multiple": False,
        "save_filename": "",
        "file_types": ("MIDI files (*.mid;*.midi)", "bad filter (*.bad)"),
    }

    main_win.file_dialog_result = ("/music/out.wav",)
    save = manager.save_file_dialog({"save_filename": "song.wav", "file_types": ["WAV Audio (*.wav)"]})
    assert save["path"] == "/music/out.wav"
    assert main_win.file_dialog_call["dialog_type"] == 30
    assert main_win.file_dialog_call["save_filename"] == "song.wav"

    main_win.file_dialog_result = None
    cancelled = manager.open_file_dialog({})
    assert cancelled["ok"] is True and cancelled["canceled"] is True and cancelled["paths"] == []

    opened = manager.open_window("jobs", project_id="proj_1")
    assert opened["created"] is True
    child = fake_wv.created[-1]
    child.file_dialog_result = ("C:\\exports\\song.wav",)
    bridge = child.kwargs["js_api"]
    bridged = bridge.save_file_dialog({"saveFilename": "song.wav"})
    assert bridged["ok"] is True
    assert child.file_dialog_call["dialog_type"] == 30


def test_desktop_reveal_path_delegates_platform_helper(monkeypatch):
    manager = desktop.DesktopWindowManager("http://127.0.0.1:8787", EventBus(), webview_module=_FakeWebViewModule())
    calls = []

    def fake_reveal(path):
        calls.append(path)
        return {"ok": True, "path": str(path), "mode": "select"}

    monkeypatch.setattr(desktop, "reveal_in_file_manager", fake_reveal)
    assert manager.reveal_path("/tmp/out.wav") == {"ok": True, "path": "/tmp/out.wav", "mode": "select"}
    assert calls == ["/tmp/out.wav"]


def _wait_for(predicate, timeout=2.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return False


def test_main_window_close_is_cancelled_until_frontend_resolution():
    fake_wv = _FakeWebViewModule()
    manager = desktop.DesktopWindowManager("http://127.0.0.1:8787", EventBus(), webview_module=fake_wv)
    main_win = fake_wv.create_window(title="BDF Studio", url="http://127.0.0.1:8787/?desktop=1")
    manager.attach_main_window(main_win)
    main_win.evaluate_result = True

    assert manager._handle_main_window_closing() is False
    assert _wait_for(lambda: bool(main_win.evaluated_scripts))
    assert main_win.destroyed == 0
    assert manager._close_request_active is True

    repeated = manager._handle_main_window_closing()
    assert repeated is False
    assert len(main_win.evaluated_scripts) == 1

    cancelled = manager.resolve_close_request("cancel")
    assert cancelled["ok"] is True and cancelled["cancelled"] is True
    assert manager._close_request_active is False
    assert main_win.destroyed == 0

    assert manager._handle_main_window_closing() is False
    assert _wait_for(lambda: len(main_win.evaluated_scripts) >= 2)
    resolved = manager.resolve_close_request("exit_without_saving")
    assert resolved["ok"] is True and resolved["closed"] is True
    assert main_win.destroyed == 1
    assert manager._close_confirmed is True
    assert manager._handle_main_window_closing() is None


def test_failed_confirmed_close_restores_dirty_close_protection():
    fake_wv = _FakeWebViewModule()
    manager = desktop.DesktopWindowManager("http://127.0.0.1:8787", EventBus(), webview_module=fake_wv)
    main_win = fake_wv.create_window(title="BDF Studio", url="http://127.0.0.1:8787/?desktop=1")
    manager.attach_main_window(main_win)
    main_win.evaluate_result = True

    def failing_destroy():
        raise RuntimeError("native destroy failed")

    main_win.destroy = failing_destroy
    assert manager._handle_main_window_closing() is False
    assert _wait_for(lambda: bool(main_win.evaluated_scripts))
    failed = manager.resolve_close_request("close")
    assert failed["ok"] is False
    assert manager._close_confirmed is False

    assert manager._handle_main_window_closing() is False
    assert _wait_for(lambda: len(main_win.evaluated_scripts) >= 2)
    cancelled = manager.resolve_close_request("cancel")
    assert cancelled["ok"] is True
    assert manager._close_confirmed is False


def test_main_window_close_falls_back_when_frontend_hook_is_missing():
    fake_wv = _FakeWebViewModule()
    manager = desktop.DesktopWindowManager("http://127.0.0.1:8787", EventBus(), webview_module=fake_wv)
    main_win = fake_wv.create_window(title="BDF Studio", url="http://127.0.0.1:8787/?desktop=1")
    manager.attach_main_window(main_win)
    main_win.evaluate_result = False

    assert manager._handle_main_window_closing() is False
    assert _wait_for(lambda: main_win.destroyed == 1)
    assert manager._close_confirmed is True


def test_close_fallback_does_not_overrule_cancel_during_hook_evaluation(monkeypatch):
    fake_wv = _FakeWebViewModule()
    manager = desktop.DesktopWindowManager("http://127.0.0.1:8787", EventBus(), webview_module=fake_wv)
    main_win = fake_wv.create_window(title="BDF Studio", url="http://127.0.0.1:8787/?desktop=1")
    manager.attach_main_window(main_win)
    started = threading.Event()
    release = threading.Event()

    def slow_missing_hook(_window):
        started.set()
        release.wait(2)
        return False

    monkeypatch.setattr(manager, "_evaluate_close_hook", slow_missing_hook)
    assert manager._handle_main_window_closing() is False
    assert started.wait(1)
    assert manager.resolve_close_request("cancel")["ok"] is True
    release.set()
    assert _wait_for(lambda: not any(thread.name == "openace-close-request" and thread.is_alive() for thread in threading.enumerate()))
    assert main_win.destroyed == 0


def test_retried_close_request_invalidates_stale_hook_fallback(monkeypatch):
    fake_wv = _FakeWebViewModule()
    manager = desktop.DesktopWindowManager("http://127.0.0.1:8787", EventBus(), webview_module=fake_wv)
    main_win = fake_wv.create_window(title="BDF Studio", url="http://127.0.0.1:8787/?desktop=1")
    manager.attach_main_window(main_win)
    started = threading.Event()
    release = threading.Event()
    evaluations = 0

    def slow_missing_hook(_window):
        nonlocal evaluations
        evaluations += 1
        if evaluations == 1:
            started.set()
        release.wait(2)
        return False

    monkeypatch.setattr(manager, "_evaluate_close_hook", slow_missing_hook)
    assert manager._handle_main_window_closing() is False
    assert started.wait(1)
    with manager._lock:
        manager._close_request_started_at = time.monotonic() - 13.0
    assert manager._handle_main_window_closing() is False
    release.set()
    assert _wait_for(lambda: main_win.destroyed == 1)
    assert evaluations >= 2


def test_wait_server_ready_bypasses_system_proxy(monkeypatch):
    seen_kwargs: list[dict] = []
    base_url = desktop._format_base_url("127.0.0.1", 8787)

    class _FakeResponse:
        status_code = 200

    class _FakeClient:
        def __init__(self, **kwargs):
            seen_kwargs.append(kwargs)

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def get(self, url):
            assert url == f"{base_url}/api/health"
            return _FakeResponse()

    alive_thread = type("_AliveThread", (), {"is_alive": lambda self: True})()
    monkeypatch.setattr(desktop.httpx, "Client", _FakeClient)
    desktop._wait_server_ready(base_url, alive_thread, timeout_s=1.0)
    assert seen_kwargs and seen_kwargs[0].get("trust_env") is False


def test_missing_webview_fallback_opens_browser(monkeypatch, tmp_path):
    called: list[tuple[str, str, int, bool]] = []

    monkeypatch.setattr(desktop, "_has_graphical_display", lambda: True)
    monkeypatch.setattr(desktop, "_load_webview", lambda: None)
    monkeypatch.setattr(
        desktop,
        "_fallback_to_web",
        lambda reason, host, port, open_browser: called.append((reason, host, port, open_browser)) or 0,
    )

    args = desktop.parse_args(["--host", "127.0.0.1", "--port", "8787"])
    assert args.open_browser is False
    assert desktop._main_inner(args, tmp_path / "bdf-studio.log") == 0
    assert len(called) == 1
    assert called[0][1:] == ("127.0.0.1", 8787, True)


def test_frameless_main_close_button_uses_dirty_close_handshake_before_destroy():
    fake_wv = _FakeWebViewModule()
    manager = desktop.DesktopWindowManager("http://127.0.0.1:8787", EventBus(), webview_module=fake_wv)
    main_win = fake_wv.create_window(title="BDF Studio", url="http://127.0.0.1:8787/?desktop=1")
    main_win.evaluate_result = True
    manager.attach_main_window(main_win)
    bridge = desktop.DesktopBridge(manager)
    bridge._attach_window(main_win)

    result = bridge.close_current_window()

    assert result["close_requested"] is True
    assert main_win.destroyed == 0
    assert _wait_for(lambda: bool(main_win.evaluated_scripts))
    assert "window.__bdfStudioCloseRequested" in main_win.evaluated_scripts[0]
    resolved = bridge.resolve_close_request("close")
    assert resolved["closed"] is True
    assert main_win.destroyed == 1


def test_shutdown_does_not_start_new_close_prompt():
    fake_wv = _FakeWebViewModule()
    manager = desktop.DesktopWindowManager("http://127.0.0.1:8787", EventBus(), webview_module=fake_wv)
    main_win = fake_wv.create_window(title="BDF Studio", url="http://127.0.0.1:8787/?desktop=1")
    manager.attach_main_window(main_win)
    manager.shutdown()
    assert manager._handle_main_window_closing() is None
    assert main_win.destroyed == 0
    manager.shutdown()
