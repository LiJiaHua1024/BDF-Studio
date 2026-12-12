"""Native desktop WebView shell (`pywebview`) with isolated OS sub-windows."""
from __future__ import annotations

import argparse
import ctypes
import inspect
import os
import socket
import sys
import threading
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx
import uvicorn

from openace.core.platform_utils import configure_utf8_stdio
from openace.core.service_discovery import clear_loopback_discovery, write_loopback_discovery
from openace.server import app as server_app

SUBWINDOW_SPECS: dict[str, dict[str, Any]] = {
    "mixer": {
        "title": "OpenACE Mixer",
        "width": 980,
        "height": 560,
        "min_size": (680, 420),
    },
    "video": {
        "title": "OpenACE Video Monitor",
        "width": 860,
        "height": 620,
        "min_size": (560, 420),
    },
    "setup": {
        "title": "OpenACE AI Engine Setup",
        "width": 560,
        "height": 680,
        "min_size": (440, 520),
    },
    "jobs": {
        "title": "OpenACE Render Jobs",
        "width": 540,
        "height": 620,
        "min_size": (420, 420),
    },
}

_DWMWA_USE_IMMERSIVE_DARK_MODE_PRE_20H1 = 19
_DWMWA_USE_IMMERSIVE_DARK_MODE = 20
_DWMWA_BORDER_COLOR = 34
_DWMWA_CAPTION_COLOR = 35
_DWMWA_TEXT_COLOR = 36
# Win32 COLORREF uses 0x00BBGGRR byte order (#101115 -> 0x00151110).
_DARK_CAPTION_COLORREF = 0x00151110
_DARK_TEXT_COLORREF = 0x00E8ECF0
_DARK_BORDER_COLORREF = 0x002E2623
_SWP_FRAMECHANGED_FLAGS = 0x0001 | 0x0002 | 0x0004 | 0x0010 | 0x0020


def frameless_chrome_enabled(native_frame: bool = False, environ: Mapping[str, str] | None = None) -> bool:
    """Return whether the desktop shell should use in-WebView frameless window chrome."""
    env = os.environ if environ is None else environ
    raw = str(env.get("OPENACE_NATIVE_FRAME", "0")).strip().lower()
    native_env = raw in {"1", "true", "yes", "on"}
    return not native_frame and not native_env


def desktop_icon_path() -> Path | None:
    """Return the best bundled OpenACE icon for the current desktop platform."""
    icons = Path(__file__).resolve().parent / "resources" / "icons"
    candidates = ("openace.ico", "openace.png") if os.name == "nt" else ("openace.png", "openace.ico")
    for name in candidates:
        candidate = icons / name
        if candidate.exists():
            return candidate
    return None


def _webview_start_kwargs(webview_module: Any, *, debug: bool, icon_path: Path | None) -> dict[str, Any]:
    kwargs: dict[str, Any] = {"debug": debug}
    if icon_path is not None:
        try:
            parameters = inspect.signature(webview_module.start).parameters
        except (TypeError, ValueError):
            parameters = {}
        accepts_icon = "icon" in parameters or any(
            parameter.kind is inspect.Parameter.VAR_KEYWORD for parameter in parameters.values()
        )
        if accepts_icon:
            kwargs["icon"] = str(icon_path)
    return kwargs


def _extract_win32_hwnd(window: Any) -> int | None:
    native = getattr(window, "native", None)
    if native is None:
        return None
    handle = getattr(native, "Handle", None)
    if handle is None:
        return None
    for method_name in ("ToInt64", "ToInt32"):
        converter = getattr(handle, method_name, None)
        if callable(converter):
            try:
                value = int(converter())
                if value:
                    return value
            except Exception:
                continue
    try:
        value = int(handle)
        return value or None
    except Exception:
        return None


def _apply_windows_dark_titlebar(
    window: Any,
    *,
    dwmapi: Any | None = None,
    user32: Any | None = None,
    force: bool = False,
) -> bool:
    """Enable Windows 10/11 dark DWM titlebar styling on a native WebView window."""
    if not force and os.name != "nt":
        return False
    hwnd = _extract_win32_hwnd(window)
    if not hwnd:
        return False
    try:
        if dwmapi is None:
            dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)  # type: ignore[attr-defined]
        if user32 is None:
            user32 = ctypes.WinDLL("user32", use_last_error=True)  # type: ignore[attr-defined]
    except Exception:
        return False

    try:
        hwnd_arg = ctypes.c_void_p(hwnd)
        dark_enabled = ctypes.c_int(1)
        hr = dwmapi.DwmSetWindowAttribute(
            hwnd_arg,
            ctypes.c_uint(_DWMWA_USE_IMMERSIVE_DARK_MODE),
            ctypes.byref(dark_enabled),
            ctypes.c_uint(ctypes.sizeof(dark_enabled)),
        )
        if hr != 0:
            dwmapi.DwmSetWindowAttribute(
                hwnd_arg,
                ctypes.c_uint(_DWMWA_USE_IMMERSIVE_DARK_MODE_PRE_20H1),
                ctypes.byref(dark_enabled),
                ctypes.c_uint(ctypes.sizeof(dark_enabled)),
            )

        for attr, colorref in (
            (_DWMWA_CAPTION_COLOR, _DARK_CAPTION_COLORREF),
            (_DWMWA_TEXT_COLOR, _DARK_TEXT_COLORREF),
            (_DWMWA_BORDER_COLOR, _DARK_BORDER_COLORREF),
        ):
            val = ctypes.c_uint32(colorref)
            try:
                dwmapi.DwmSetWindowAttribute(
                    hwnd_arg,
                    ctypes.c_uint(attr),
                    ctypes.byref(val),
                    ctypes.c_uint(ctypes.sizeof(val)),
                )
            except Exception:
                pass

        try:
            user32.SetWindowPos(
                hwnd_arg,
                ctypes.c_void_p(0),
                0,
                0,
                0,
                0,
                ctypes.c_uint(_SWP_FRAMECHANGED_FLAGS),
            )
        except Exception:
            pass
        return True
    except Exception:
        return False


def _attach_dark_titlebar(window: Any) -> None:
    events = getattr(window, "events", None)
    shown_slot = getattr(events, "shown", None)
    if shown_slot is not None:
        shown_slot += lambda *_args, target=window: _apply_windows_dark_titlebar(target)
    if getattr(window, "native", None) is not None:
        _apply_windows_dark_titlebar(window)


def _load_webview() -> Any | None:
    try:
        import webview  # type: ignore[import-not-found]

        return webview
    except ImportError:
        return None


def _has_graphical_display() -> bool:
    if os.name == "nt" or sys.platform == "darwin":
        return True
    return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))


def _connect_host(bind_host: str) -> str:
    if bind_host in {"0.0.0.0", "::", ""}:
        return "127.0.0.1"
    return bind_host


def _resolve_listen_port(host: str, preferred_port: int, *, strict_port: bool = False) -> int:
    connect = _connect_host(host)
    family = socket.AF_INET6 if ":" in connect else socket.AF_INET
    try:
        with socket.socket(family, socket.SOCK_STREAM) as probe:
            probe.bind((connect, preferred_port))
            return preferred_port
    except OSError:
        if strict_port or preferred_port == 0:
            raise
    with socket.socket(family, socket.SOCK_STREAM) as free_sock:
        free_sock.bind((connect, 0))
        return int(free_sock.getsockname()[1])


def _wait_server_ready(base_url: str, server_thread: threading.Thread, timeout_s: float = 15.0) -> None:
    deadline = time.monotonic() + timeout_s
    health_url = f"{base_url}/api/health"
    while time.monotonic() < deadline:
        if not server_thread.is_alive():
            raise RuntimeError("OpenACE backend thread exited before becoming healthy")
        try:
            response = httpx.get(health_url, timeout=0.5)
            if response.status_code == 200:
                return
        except Exception:
            time.sleep(0.1)
    raise RuntimeError(f"OpenACE backend did not respond at {health_url} within {timeout_s:.1f}s")


class DesktopBridge:
    """Thin pywebview js_api adapter scoped to the exact window that receives it."""

    def __init__(self, manager: DesktopWindowManager) -> None:
        self._manager = manager
        self._window: Any | None = None

    def _attach_window(self, window: Any) -> None:
        self._window = window

    def capabilities(self) -> dict[str, Any]:
        return self._manager.capabilities()

    def open_window(self, kind: str, project_id: str | None = None) -> dict[str, Any]:
        return self._manager.open_window(kind, project_id=project_id)

    def close_window(self, kind: str) -> dict[str, Any]:
        return self._manager.close_window(kind)

    def set_title(self, title: str) -> dict[str, Any]:
        return self._manager.set_title(title)

    def current_window_state(self) -> dict[str, Any]:
        window = self._window
        if window is None:
            return {
                "ok": False,
                "error": "current native window is not attached",
                "minimized": False,
                "maximized": False,
                "frameless": self._manager.frameless,
            }
        return {
            "ok": True,
            "minimized": bool(getattr(window, "minimized", False)),
            "maximized": bool(getattr(window, "maximized", False)),
            "frameless": self._manager.frameless,
        }

    def minimize_current_window(self) -> dict[str, Any]:
        window = self._window
        method = getattr(window, "minimize", None) if window is not None else None
        if not callable(method):
            state = self.current_window_state()
            state["ok"] = False
            state["error"] = "current native window does not support minimize"
            return state
        try:
            method()
        except Exception as exc:
            state = self.current_window_state()
            state["ok"] = False
            state["error"] = str(exc)
            return state
        state = self.current_window_state()
        if state["ok"]:
            state["minimized"] = True
        return state

    def toggle_maximize_current_window(self) -> dict[str, Any]:
        window = self._window
        if window is None:
            state = self.current_window_state()
            state["error"] = "current native window does not support maximize"
            return state
        maximized = bool(getattr(window, "maximized", False))
        method_name = "restore" if maximized else "maximize"
        method = getattr(window, method_name, None)
        if not callable(method):
            state = self.current_window_state()
            state["ok"] = False
            state["error"] = f"current native window does not support {method_name}"
            return state
        try:
            method()
        except Exception as exc:
            state = self.current_window_state()
            state["ok"] = False
            state["error"] = str(exc)
            return state
        state = self.current_window_state()
        if state["ok"]:
            state["minimized"] = False
            state["maximized"] = not maximized
        return state

    def close_current_window(self) -> dict[str, Any]:
        window = self._window
        method = None
        for method_name in ("destroy", "close"):
            candidate = getattr(window, method_name, None) if window is not None else None
            if callable(candidate):
                method = candidate
                break
        if method is None:
            state = self.current_window_state()
            state["ok"] = False
            state["error"] = "current native window does not support close"
            return state
        try:
            method()
        except Exception as exc:
            state = self.current_window_state()
            state["ok"] = False
            state["error"] = str(exc)
            return state
        return {"ok": True, "closed": True, "frameless": self._manager.frameless}


class DesktopWindowManager:
    """Thread-safe controller for the main WebView window and native sub-windows."""

    def __init__(
        self,
        base_url: str,
        event_bus: Any,
        *,
        webview_module: Any | None = None,
        frameless: bool = True,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.event_bus = event_bus
        self._webview = webview_module
        self.frameless = bool(frameless)
        self.window_chrome = "frameless" if self.frameless else "native"
        self._lock = threading.RLock()
        self._main_window: Any | None = None
        self._subwindows: dict[str, Any] = {}
        self._subwindow_urls: dict[str, str] = {}

    def _require_webview(self) -> Any:
        if self._webview is None:
            self._webview = _load_webview()
        if self._webview is None:
            raise RuntimeError("pywebview is not installed")
        return self._webview

    def create_bridge(self) -> DesktopBridge:
        return DesktopBridge(self)

    def create_window(self, **kwargs: Any) -> Any:
        """Create a pywebview window with a bridge bound to that exact window."""
        webview_module = self._require_webview()
        bridge = self.create_bridge()
        kwargs.setdefault("js_api", bridge)
        kwargs.setdefault("frameless", self.frameless)
        kwargs.setdefault("easy_drag", False)
        window = webview_module.create_window(**kwargs)
        bridge._attach_window(window)
        return window

    def main_window_url(self) -> str:
        return f"{self.base_url}/?desktop=1&chrome={self.window_chrome}"

    def subwindow_url(self, kind: str, project_id: str | None = None) -> str:
        normalized = str(kind or "").strip().lower()
        if normalized not in SUBWINDOW_SPECS:
            raise ValueError(f"unsupported subwindow kind: {kind!r}")
        url = f"{self.base_url}/?desktop=1&window={normalized}&chrome={self.window_chrome}"
        if project_id:
            url += f"&project={quote(str(project_id))}"
        return url

    def _publish_windows(self) -> None:
        if self.event_bus is not None:
            self.event_bus.publish("desktop_windows", {"open_windows": self.open_kinds()})

    def open_kinds(self) -> list[str]:
        with self._lock:
            return sorted(self._subwindows.keys())

    def attach_main_window(self, window: Any) -> None:
        with self._lock:
            self._main_window = window
        _attach_dark_titlebar(window)
        events = getattr(window, "events", None)
        if events is not None and hasattr(events, "closed"):
            events.closed += self.close_all_subwindows

    def capabilities(self) -> dict[str, Any]:
        with self._lock:
            return {
                "desktop_mode": True,
                "backend": "pywebview",
                "supports_subwindows": True,
                "frameless": self.frameless,
                "window_chrome": self.window_chrome,
                "open_windows": sorted(self._subwindows.keys()),
                "available_kinds": list(SUBWINDOW_SPECS.keys()),
            }

    @staticmethod
    def _bring_to_front(window: Any) -> None:
        for method_name in ("restore", "show"):
            method = getattr(window, method_name, None)
            if callable(method):
                try:
                    method()
                except Exception:
                    pass

    def open_window(self, kind: str, project_id: str | None = None) -> dict[str, Any]:
        normalized = str(kind or "").strip().lower()
        if normalized not in SUBWINDOW_SPECS:
            raise ValueError(f"unsupported subwindow kind: {kind!r}")
        url = self.subwindow_url(normalized, project_id=project_id)
        spec = SUBWINDOW_SPECS[normalized]

        with self._lock:
            existing = self._subwindows.get(normalized)
            if existing is not None:
                prev_url = self._subwindow_urls.get(normalized)
                if prev_url != url and hasattr(existing, "load_url"):
                    try:
                        existing.load_url(url)
                        self._subwindow_urls[normalized] = url
                    except Exception:
                        pass
                self._bring_to_front(existing)
                return {
                    "ok": True,
                    "kind": normalized,
                    "created": False,
                    "url": url,
                    "open_windows": sorted(self._subwindows.keys()),
                }

        child = self.create_window(
            title=spec["title"],
            url=url,
            width=spec["width"],
            height=spec["height"],
            min_size=spec["min_size"],
            background_color="#101115",
        )
        _attach_dark_titlebar(child)
        with self._lock:
            self._subwindows[normalized] = child
            self._subwindow_urls[normalized] = url

        events = getattr(child, "events", None)
        if events is not None and hasattr(events, "closed"):
            def _on_closed(*_args: Any, key: str = normalized, target: Any = child) -> None:
                removed = False
                with self._lock:
                    if self._subwindows.get(key) is target:
                        self._subwindows.pop(key, None)
                        self._subwindow_urls.pop(key, None)
                        removed = True
                if removed:
                    self._publish_windows()

            events.closed += _on_closed

        self._publish_windows()
        return {
            "ok": True,
            "kind": normalized,
            "created": True,
            "url": url,
            "open_windows": self.open_kinds(),
        }

    def close_window(self, kind: str) -> dict[str, Any]:
        normalized = str(kind or "").strip().lower()
        with self._lock:
            child = self._subwindows.pop(normalized, None)
            self._subwindow_urls.pop(normalized, None)
        if child is not None and hasattr(child, "destroy"):
            try:
                child.destroy()
            except Exception:
                pass
        self._publish_windows()
        return {"ok": True, "kind": normalized, "closed": child is not None, "open_windows": self.open_kinds()}

    def close_all_subwindows(self) -> None:
        with self._lock:
            children = list(self._subwindows.values())
            self._subwindows.clear()
            self._subwindow_urls.clear()
        for child in children:
            if hasattr(child, "destroy"):
                try:
                    child.destroy()
                except Exception:
                    pass
        if children:
            self._publish_windows()

    def set_title(self, title: str) -> dict[str, Any]:
        clean = str(title or "OpenACE Studio").strip() or "OpenACE Studio"
        with self._lock:
            main_win = self._main_window
        if main_win is not None:
            setter = getattr(main_win, "set_title", None)
            if callable(setter):
                try:
                    setter(clean)
                except Exception:
                    pass
            elif hasattr(main_win, "title"):
                try:
                    main_win.title = clean
                except Exception:
                    pass
        return {"ok": True, "title": clean}


def _fallback_to_web(reason: str, host: str, port: int, open_browser: bool) -> int:
    print(f"[OpenACE] {reason}; falling back to browser server mode.")
    server_args = ["--host", host, "--port", str(port)]
    if open_browser:
        server_args.append("--open-browser")
    server_app.run(server_args)
    return 0


def main(argv: list[str] | None = None) -> int:
    configure_utf8_stdio()
    parser = argparse.ArgumentParser(prog="openace-desktop")
    parser.add_argument("--host", default=os.environ.get("OPENACE_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("OPENACE_PORT", "8787")))
    parser.add_argument("--strict-port", action="store_true")
    parser.add_argument("--web", action="store_true", help="run plain web server instead of desktop WebView")
    parser.add_argument("--native-frame", action="store_true", help="use the native OS titlebar instead of frameless OpenACE chrome")
    parser.add_argument("--open-browser", action="store_true")
    parser.add_argument("--debug", action="store_true")
    args, _ = parser.parse_known_args(argv)

    if args.web or os.environ.get("OPENACE_WEB") == "1":
        return _fallback_to_web("Web mode requested", args.host, args.port, args.open_browser)

    if not _has_graphical_display():
        return _fallback_to_web("No graphical display detected", args.host, args.port, args.open_browser)

    webview = _load_webview()
    if webview is None:
        return _fallback_to_web("pywebview is not installed (install with `pip install -e .[desktop]`)", args.host, args.port, args.open_browser)

    listen_port = _resolve_listen_port(args.host, args.port, strict_port=args.strict_port)
    connect = _connect_host(args.host)
    base_url = f"http://{connect}:{listen_port}"
    frameless = frameless_chrome_enabled(args.native_frame)
    manager = DesktopWindowManager(base_url, server_app.event_bus, webview_module=webview, frameless=frameless)
    server_app.set_desktop_window_manager(manager)

    config = uvicorn.Config(server_app.app, host=args.host, port=listen_port, log_level="warning")
    server = uvicorn.Server(config)
    server_thread = threading.Thread(target=server.run, daemon=True, name="openace-desktop-server")
    server_thread.start()
    write_loopback_discovery(args.host, listen_port)

    try:
        _wait_server_ready(base_url, server_thread)
        main_window = manager.create_window(
            title="OpenACE Studio",
            url=manager.main_window_url(),
            width=1440,
            height=900,
            min_size=(1060, 680),
            background_color="#101115",
        )
        manager.attach_main_window(main_window)
        webview.start(**_webview_start_kwargs(webview, debug=args.debug, icon_path=desktop_icon_path()))
    finally:
        manager.close_all_subwindows()
        server_app.set_desktop_window_manager(None)
        server.should_exit = True
        server_thread.join(timeout=4.0)
        clear_loopback_discovery()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
