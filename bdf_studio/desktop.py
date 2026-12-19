"""Native desktop WebView shell (`pywebview`) with isolated OS sub-windows."""
from __future__ import annotations

import argparse
import ctypes
import html
import inspect
import logging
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

from bdf_studio.core.desktop_files import (
    dialog_paths,
    normalize_dialog_file_types,
    reveal_in_file_manager,
)
from bdf_studio.core.desktop_logging import configure_desktop_logging
from bdf_studio.core.desktop_state import (
    DesktopStateStore,
    desktop_state_path,
    resolve_window_geometry,
)
from bdf_studio.core.platform_utils import configure_utf8_stdio, env_get
from bdf_studio.core.service_discovery import clear_loopback_discovery, write_loopback_discovery
from bdf_studio.server import app as server_app

SUBWINDOW_SPECS: dict[str, dict[str, Any]] = {
    "mixer": {
        "title": "BDF Studio Mixer",
        "width": 980,
        "height": 560,
        "min_size": (680, 420),
    },
    "video": {
        "title": "BDF Studio Video Monitor",
        "width": 860,
        "height": 620,
        "min_size": (560, 420),
    },
    "setup": {
        "title": "BDF Studio AI Engine Setup",
        "width": 560,
        "height": 680,
        "min_size": (440, 520),
    },
    "jobs": {
        "title": "BDF Studio Render Jobs",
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
# Win32 COLORREF uses 0x00BBGGRR byte order (#0B111B -> 0x001B110B).
_DARK_CAPTION_COLORREF = 0x001B110B
_DARK_TEXT_COLORREF = 0x00FFF3E8
_DARK_BORDER_COLORREF = 0x00442D1E
_SWP_FRAMECHANGED_FLAGS = 0x0001 | 0x0002 | 0x0004 | 0x0010 | 0x0020

logger = logging.getLogger("bdf_studio.desktop")


def desktop_icon_svg_markup() -> str:
    """Return the bundled BDF Studio SVG emblem for embedding in the local splash page."""
    icons = Path(__file__).resolve().parent / "resources" / "icons"
    for name in ("bdf-studio-icon.svg",):
        icon = icons / name
        try:
            return icon.read_text(encoding="utf-8")
        except OSError:
            continue
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" width="64" height="64" viewBox="0 0 64 64" aria-hidden="true">'
        '<rect x="3" y="3" width="58" height="58" rx="16" fill="#0B111B" stroke="#00C8FF" stroke-width="2"/>'
        '</svg>'
    )


def _splash_page(
    *,
    status_zh: str,
    status_en: str,
    error: str | None = None,
    log_path: str | Path | None = None,
) -> str:
    escaped_error = html.escape(error or "")
    escaped_log = html.escape(str(log_path or ""))
    error_block = ""
    spinner = '<div class="splash-spinner" aria-hidden="true"></div>'
    if error is not None:
        spinner = ""
        log_line = f'<div class="splash-log-path">日志 / Log: <code>{escaped_log}</code></div>' if log_path else ""
        error_block = (
            '<div class="splash-error" role="alert">'
            '<strong>初始化失败 / Initialization failed</strong>'
            f'<pre>{escaped_error}</pre>'
            '</div>'
            f'{log_line}'
        )
    markup = desktop_icon_svg_markup()
    return f'''<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>BDF Studio</title>
<style>
html, body {{
  margin: 0;
  width: 100%;
  height: 100%;
  overflow: hidden;
  background: #070b12;
  color: #e8f3ff;
  font-family: "Inter", "Segoe UI", "Microsoft YaHei", system-ui, sans-serif;
}}
.bdf-splash {{
  box-sizing: border-box;
  width: 100%;
  height: 100%;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 13px;
  padding: 42px;
  position: relative;
  user-select: none;
  background:
    radial-gradient(circle at 50% 33%, rgba(82, 116, 255, 0.15), transparent 34%),
    linear-gradient(180deg, #13141a 0%, #0e0f12 100%);
}}
.bdf-splash-hero {{
  display: contents;
  cursor: move;
}}
.bdf-splash-mark {{
  width: 74px;
  height: 74px;
  filter: drop-shadow(0 10px 28px rgba(50, 86, 220, 0.34));
}}
.bdf-splash-mark svg {{
  width: 74px;
  height: 74px;
  display: block;
}}
.bdf-splash h1 {{
  margin: 0;
  font-size: 22px;
  line-height: 1.2;
  letter-spacing: 0.01em;
  font-weight: 700;
}}
.bdf-splash-status-zh {{
  margin: 0;
  color: #cdd7ef;
  font-size: 14px;
}}
.bdf-splash-status-en {{
  margin: -6px 0 0;
  color: #758096;
  font-size: 11px;
}}
.splash-spinner {{
  width: 24px;
  height: 24px;
  border-radius: 999px;
  border: 2px solid rgba(116, 146, 255, 0.18);
  border-top-color: #7ba0ff;
  animation: bdf-splash-spin 0.9s linear infinite;
}}
.splash-close {{
  position: absolute;
  top: 8px;
  right: 8px;
  width: 31px;
  height: 28px;
  border: 1px solid transparent;
  border-radius: 7px;
  background: transparent;
  color: #9aa6bb;
  font-size: 18px;
  line-height: 1;
  cursor: pointer;
}}
.splash-close:hover {{
  color: #ffffff;
  background: rgba(220, 38, 38, 0.86);
  border-color: rgba(248, 113, 113, 0.72);
}}
.splash-error {{
  max-width: 650px;
  max-height: 38vh;
  overflow: auto;
  box-sizing: border-box;
  padding: 12px 14px;
  border: 1px solid rgba(248, 113, 113, 0.35);
  border-radius: 10px;
  background: rgba(90, 22, 28, 0.38);
  color: #ffd7d7;
  font-size: 12px;
  cursor: default;
  user-select: text;
}}
.splash-error pre {{
  white-space: pre-wrap;
  word-break: break-word;
  margin: 8px 0 0;
  font: 11px/1.45 "Cascadia Mono", "Consolas", monospace;
}}
.splash-log-path {{
  max-width: 700px;
  color: #8792a8;
  font-size: 11px;
  word-break: break-all;
  cursor: default;
  user-select: text;
}}
.splash-log-path code {{
  color: #c8d3ed;
}}
@keyframes bdf-splash-spin {{
  to {{ transform: rotate(360deg); }}
}}
</style>
</head>
<body>
<main class="bdf-splash">
  <button type="button" class="splash-close" aria-label="Close" onclick="bdfSplashClose()">×</button>
  <div class="bdf-splash-hero pywebview-drag-region">
    <div class="bdf-splash-mark" aria-hidden="true">{markup}</div>
    <h1>BDF Studio</h1>
    <p class="bdf-splash-status-zh">{html.escape(status_zh)}</p>
    <p class="bdf-splash-status-en">{html.escape(status_en)}</p>
    {spinner}
  </div>
  {error_block}
</main>
<script>
function bdfSplashClose() {{
  var api = window.pywebview && window.pywebview.api;
  if (api && typeof api.close_current_window === 'function') {{
    api.close_current_window();
    return;
  }}
  window.close();
}}
</script>
</body>
</html>'''


def desktop_splash_html() -> str:
    """Instant local loading page shown while the embedded backend becomes healthy."""
    return _splash_page(
        status_zh="正在初始化本地引擎与界面…",
        status_en="Initializing the local engine and interface…",
    )


def desktop_error_html(error: str, log_path: str | Path | None = None) -> str:
    """Failure page shown inside the already-open window when backend startup fails."""
    return _splash_page(
        status_zh="本地引擎未能完成初始化",
        status_en="The local engine could not finish initializing",
        error=error,
        log_path=log_path,
    )



def frameless_chrome_enabled(native_frame: bool = False, environ: Mapping[str, str] | None = None) -> bool:
    """Return whether the desktop shell should use in-WebView frameless window chrome."""
    env = os.environ if environ is None else environ
    raw_val = env.get("BDF_STUDIO_NATIVE_FRAME")
    if raw_val is None:
        raw_val = env.get("OPENACE_NATIVE_FRAME", "0")
    raw = str(raw_val).strip().lower()
    native_env = raw in {"1", "true", "yes", "on"}
    return not native_frame and not native_env


def restore_subwindows_enabled(
    disabled: bool = False,
    environ: Mapping[str, str] | None = None,
) -> bool:
    """Automatic child-window restoration is opt-out; geometry persistence remains enabled."""
    if disabled:
        return False
    env = os.environ if environ is None else environ
    raw_val = env.get("BDF_STUDIO_RESTORE_SUBWINDOWS")
    if raw_val is None:
        raw_val = env.get("OPENACE_RESTORE_SUBWINDOWS", "")
    raw = str(raw_val).strip().lower()
    return raw not in {"0", "false", "no", "off"}


def _webview_screens(webview_module: Any) -> list[Any]:
    """Best-effort logical screen rectangles; validation falls back safely when unavailable."""
    try:
        screens = getattr(webview_module, "screens", [])
        return list(screens or [])
    except Exception:
        logger.debug("Unable to enumerate desktop screens before window creation", exc_info=True)
        return []


def _safe_getattr(value: Any, name: str, default: Any = None) -> Any:
    try:
        return getattr(value, name, default)
    except Exception:
        return default


def _native_window_maximized(window: Any) -> bool | None:
    """Best-effort native maximized probe used to order asynchronous pywebview events.

    pywebview emits ``maximized`` and ``resized`` on independent handler threads. WinForms in
    particular emits both from the same native resize callback, so a resize handler can win the
    race and accidentally treat the maximized screen size as the normal restore rectangle. The
    public pywebview ``window.maximized`` attribute is stale, but native hosts expose enough
    state for a narrow best-effort check. ``None`` means the host does not expose a readable
    state and callers must fall back to event-tracked state.
    """
    native = _safe_getattr(window, "native")
    if native is None:
        return None
    for method_name in ("isMinimized", "is_minimized"):
        method = _safe_getattr(native, method_name)
        if callable(method):
            try:
                if method():
                    return None
            except Exception:
                pass
    for method_name in ("isMaximized", "is_maximized"):
        method = _safe_getattr(native, method_name)
        if callable(method):
            try:
                return bool(method())
            except Exception:
                pass
    state = _safe_getattr(native, "WindowState")
    if state is None:
        window_state = _safe_getattr(native, "windowState")
        if callable(window_state):
            try:
                state = window_state()
            except Exception:
                state = None
    if state is not None:
        try:
            if "maximized" in str(state).lower():
                return True
            if "minimized" in str(state).lower():
                return None
            if "normal" in str(state).lower():
                return False
        except Exception:
            pass
    return None


def _native_window_minimized(window: Any) -> bool:
    """Best-effort positive minimized probe; unknown states are treated as not minimized."""
    native = _safe_getattr(window, "native")
    if native is None:
        return False
    for method_name in ("isMinimized", "is_minimized"):
        method = _safe_getattr(native, method_name)
        if callable(method):
            try:
                if method():
                    return True
            except Exception:
                pass
    state = _safe_getattr(native, "WindowState")
    if state is None:
        window_state = _safe_getattr(native, "windowState")
        if callable(window_state):
            try:
                state = window_state()
            except Exception:
                state = None
    try:
        return state is not None and "minimized" in str(state).lower()
    except Exception:
        return False


def _read_live_window_geometry(window: Any) -> dict[str, int]:
    """Read pywebview's public geometry properties from a live backend window.

    Production callers invoke this after native creation or from pywebview's ``shown`` event.
    A missing/uninitialized ``gui`` attribute rejects pre-start windows without blocking in
    pywebview's shown-event-backed properties; lightweight fake windows without that attribute
    remain directly readable in tests.
    """
    if hasattr(window, "gui") and getattr(window, "gui", None) is None:
        return {}
    try:
        geometry = {
            "x": int(round(float(window.x))),
            "y": int(round(float(window.y))),
            "width": int(round(float(window.width))),
            "height": int(round(float(window.height))),
        }
    except (AttributeError, TypeError, ValueError, OverflowError):
        return {}
    except Exception:
        logger.debug("Unable to read live native window geometry", exc_info=True)
        return {}
    if geometry["width"] <= 0 or geometry["height"] <= 0:
        return {}
    return geometry


def desktop_icon_path() -> Path | None:
    """Return the best bundled BDF Studio icon for the current desktop platform."""
    icons = Path(__file__).resolve().parent / "resources" / "icons"
    candidates = (
        ("bdf-studio-icon.ico", "bdf-studio-icon.png")
        if os.name == "nt"
        else ("bdf-studio-icon.png", "bdf-studio-icon.ico")
    )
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
    native = _safe_getattr(window, "native")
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
    clean = str(bind_host or "").strip().strip("[]")
    if clean in {"0.0.0.0", "::", ""}:
        return "127.0.0.1"
    return clean


def _format_base_url(host: str, port: int) -> str:
    clean = str(host or "").strip().strip("[]")
    url_host = f"[{clean}]" if ":" in clean else clean
    return f"http://{url_host}:{int(port)}"


def _resolve_listen_port(host: str, preferred_port: int, *, strict_port: bool = False) -> int:
    connect = _connect_host(host)
    family = socket.AF_INET6 if ":" in connect else socket.AF_INET
    try:
        with socket.socket(family, socket.SOCK_STREAM) as probe:
            probe.bind((connect, preferred_port))
            return int(probe.getsockname()[1])
    except OSError:
        if strict_port or preferred_port == 0:
            raise
    with socket.socket(family, socket.SOCK_STREAM) as free_sock:
        free_sock.bind((connect, 0))
        return int(free_sock.getsockname()[1])


def _wait_for_initial_document_ready(window: Any, timeout: float = 4.0, paint_settle: float = 0.12) -> None:
    """Let the inline Splash document load/paint before replacing it with the workstation URL.

    pywebview's ``shown`` event can precede WebView2 document rendering. Waiting for the first
    ``loaded`` event prevents a fast local backend from cancelling the inline Splash before it
    ever becomes visible; the short settle time gives the compositor a chance to present one
    dark frame. The bounded wait avoids trapping error handling if a platform never emits the
    event for inline HTML.
    """
    loaded_event = getattr(getattr(window, "events", None), "loaded", None)
    wait = getattr(loaded_event, "wait", None)
    if not callable(wait):
        return
    try:
        if wait(timeout):
            time.sleep(max(0.0, paint_settle))
    except Exception:
        logger.debug("Initial Splash document readiness wait failed", exc_info=True)


def _wait_server_ready(base_url: str, server_thread: threading.Thread, timeout_s: float = 15.0) -> None:
    deadline = time.monotonic() + timeout_s
    health_url = f"{base_url}/api/health"
    with httpx.Client(trust_env=False, timeout=0.5) as client:
        while time.monotonic() < deadline:
            if not server_thread.is_alive():
                raise RuntimeError("BDF Studio backend thread exited before becoming healthy")
            try:
                response = client.get(health_url)
                if response.status_code == 200:
                    return
            except Exception:
                time.sleep(0.1)
    raise RuntimeError(f"BDF Studio backend did not respond at {health_url} within {timeout_s:.1f}s")


def _load_error_page(window: Any, error: str, log_path: str | Path) -> None:
    try:
        window.load_html(desktop_error_html(error, log_path))
    except Exception:
        logger.exception("Unable to render desktop startup error page")


def _navigate_to_app_when_ready(
    window: Any,
    app_url: str,
    server_thread: threading.Thread,
    base_url: str,
    log_path: str | Path,
    on_ready: Any | None = None,
) -> None:
    """Replace the instant splash page with the real app only after backend health succeeds."""
    try:
        _wait_server_ready(base_url, server_thread)
    except Exception as exc:
        logger.exception("BDF Studio backend failed before the desktop shell became ready")
        _wait_for_initial_document_ready(window)
        _load_error_page(window, str(exc), log_path)
        return
    try:
        _wait_for_initial_document_ready(window)
        window.load_url(app_url)
        logger.info("Desktop backend healthy; navigated main window to %s", app_url)
        if callable(on_ready):
            try:
                on_ready()
            except Exception:
                logger.exception("Desktop post-navigation initialization failed")
    except Exception as exc:
        logger.exception("BDF Studio desktop window failed to navigate to the healthy backend")
        _load_error_page(window, str(exc), log_path)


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

    def open_file_dialog(self, options: dict[str, Any] | None = None) -> dict[str, Any]:
        return self._manager.open_file_dialog(options, window=self._window)

    def open_folder_dialog(self, options: dict[str, Any] | None = None) -> dict[str, Any]:
        return self._manager.open_folder_dialog(options, window=self._window)

    def save_file_dialog(self, options: dict[str, Any] | None = None) -> dict[str, Any]:
        return self._manager.save_file_dialog(options, window=self._window)

    def reveal_path(self, path: str) -> dict[str, Any]:
        return self._manager.reveal_path(path)

    def resolve_close_request(self, action: str) -> dict[str, Any]:
        return self._manager.resolve_close_request(action)

    def close_current_window(self) -> dict[str, Any]:
        window = self._window
        close_request = self._manager.request_programmatic_close(window)
        if close_request is not None:
            return close_request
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


def _invoke_file_dialog_on_gui_thread(window: Any, method: Any, *args: Any, **kwargs: Any) -> tuple[bool, Any]:
    """Invoke WinForms file dialogs on the owning STA GUI thread when possible.

    pywebview's GTK/Cocoa/Qt backends marshal file dialogs internally. WinForms exposes
    the same public API but native OpenFileDialog/SaveFileDialog OLE calls are STA/UI-thread
    sensitive, while pywebview JS bridge methods run on Python worker threads. Use the
    backend-owned window handle only as a threading marshaller on Windows; the dialog itself
    is still the public ``window.create_file_dialog`` API. Other platforms/backends simply
    return ``handled=False`` and use the normal direct call.
    """
    if os.name != "nt":
        return False, None
    native = getattr(window, "native", None)
    invoke = getattr(native, "Invoke", None)
    if not callable(invoke):
        return False, None
    try:
        from System import Func, Type  # type: ignore[import-not-found]
    except Exception:
        return False, None
    result: dict[str, Any] = {}

    def invoke_dialog() -> None:
        try:
            result["value"] = method(*args, **kwargs)
        except Exception as exc:
            result["error"] = exc

    try:
        invoke(Func[Type](invoke_dialog))
    except Exception:
        return False, None
    if "error" in result:
        raise result["error"]
    return True, result.get("value")


class DesktopWindowManager:
    """Thread-safe controller for the main WebView window and native sub-windows."""

    def __init__(
        self,
        base_url: str,
        event_bus: Any,
        *,
        webview_module: Any | None = None,
        frameless: bool = True,
        state_store: DesktopStateStore | None = None,
        screens_provider: Any | None = None,
        restore_subwindows: bool = True,
        security_token: str | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.event_bus = event_bus
        self._webview = webview_module
        self.frameless = bool(frameless)
        self.window_chrome = "frameless" if self.frameless else "native"
        self._state_store = state_store
        self._screens_provider = screens_provider
        self.restore_subwindows = bool(restore_subwindows)
        self._lock = threading.RLock()
        self._main_window: Any | None = None
        self._subwindows: dict[str, Any] = {}
        self._subwindow_urls: dict[str, str] = {}
        self._tracked_windows: dict[int, tuple[str, Any]] = {}
        self._window_geometry: dict[int, dict[str, Any]] = {}
        self._shutting_down = False
        self._restored_subwindows = False
        self.security_token = security_token or None
        self._close_confirmed = False
        self._close_request_active = False
        self._close_request_generation = 0
        self._close_request_started_at = 0.0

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

    def _screens(self) -> list[Any]:
        provider = self._screens_provider
        if provider is not None:
            try:
                return list(provider() or [])
            except Exception:
                logger.debug("Desktop screens provider failed", exc_info=True)
                return []
        if self._webview is not None:
            return _webview_screens(self._webview)
        return []

    def creation_geometry(
        self,
        kind: str,
        *,
        default_width: int,
        default_height: int,
        min_width: int,
        min_height: int,
    ) -> dict[str, Any]:
        saved = self._state_store.window_state(kind) if self._state_store is not None else None
        return resolve_window_geometry(
            saved,
            self._screens(),
            default_width=default_width,
            default_height=default_height,
            min_width=min_width,
            min_height=min_height,
        )

    @staticmethod
    def _event_int(value: Any) -> int | None:
        try:
            return int(round(float(value)))
        except (TypeError, ValueError, OverflowError):
            return None

    @staticmethod
    def _initial_geometry_from_window(window: Any) -> dict[str, Any]:
        kwargs = getattr(window, "kwargs", {})
        if not isinstance(kwargs, dict):
            kwargs = {}
        return {
            "x": getattr(window, "initial_x", kwargs.get("x")),
            "y": getattr(window, "initial_y", kwargs.get("y")),
            "width": getattr(window, "initial_width", kwargs.get("width")),
            "height": getattr(window, "initial_height", kwargs.get("height")),
            "maximized": bool(getattr(window, "maximized", kwargs.get("maximized", False))),
        }

    def _tracked_snapshot(self, window: Any) -> dict[str, Any]:
        with self._lock:
            return dict(self._window_geometry.get(id(window)) or {})

    def _record_tracked_window(self, kind: str, window: Any) -> None:
        if self._state_store is None:
            return
        snapshot = self._tracked_snapshot(window)
        if snapshot:
            self._state_store.record_window_geometry(kind, snapshot)

    def _untrack_window(self, window: Any) -> None:
        with self._lock:
            key = id(window)
            self._tracked_windows.pop(key, None)
            self._window_geometry.pop(key, None)

    def _track_window_geometry(self, kind: str, window: Any, initial_geometry: dict[str, Any] | None) -> None:
        initial = dict(initial_geometry or self._initial_geometry_from_window(window))
        tracked = {
            "x": initial.get("x"),
            "y": initial.get("y"),
            "width": initial.get("width"),
            "height": initial.get("height"),
            "maximized": bool(initial.get("maximized", False)),
        }
        key = id(window)
        with self._lock:
            self._tracked_windows[key] = (kind, window)
            self._window_geometry[key] = tracked

        def persist() -> None:
            if self._state_store is None:
                return
            with self._lock:
                snapshot = dict(tracked)
            self._state_store.record_window_geometry(kind, snapshot)

        def on_moved(x: Any = None, y: Any = None) -> None:
            x_value = self._event_int(x)
            y_value = self._event_int(y)
            minimized_position = x_value is not None and y_value is not None and x_value <= -30000 and y_value <= -30000
            if x_value is None or y_value is None or minimized_position or _native_window_minimized(window):
                return
            with self._lock:
                maximized = _native_window_maximized(window)
                if maximized is None:
                    maximized = bool(tracked.get("maximized"))
                tracked["maximized"] = bool(maximized)
                if not maximized:
                    tracked["x"] = x_value
                    tracked["y"] = y_value
            persist()

        def on_resized(width: Any = None, height: Any = None) -> None:
            width_value = self._event_int(width)
            height_value = self._event_int(height)
            transient_minimized_size = (
                width_value is not None
                and height_value is not None
                and (width_value < 32 or height_value < 32)
            )
            if width_value is None or height_value is None or transient_minimized_size or _native_window_minimized(window):
                return
            with self._lock:
                maximized = _native_window_maximized(window)
                if maximized is None:
                    maximized = bool(tracked.get("maximized"))
                tracked["maximized"] = bool(maximized)
                if not maximized:
                    tracked["width"] = width_value
                    tracked["height"] = height_value
            persist()

        def on_maximized() -> None:
            with self._lock:
                tracked["maximized"] = True
            try:
                window.maximized = True
                window.minimized = False
            except Exception:
                pass
            persist()

        def on_restored() -> None:
            with self._lock:
                tracked["maximized"] = False
            try:
                window.maximized = False
                window.minimized = False
            except Exception:
                pass
            persist()

        def on_minimized() -> None:
            try:
                window.minimized = True
            except Exception:
                pass

        events = getattr(window, "events", None)
        if events is None:
            return
        for event_name, handler in (
            ("moved", on_moved),
            ("resized", on_resized),
            ("maximized", on_maximized),
            ("restored", on_restored),
            ("minimized", on_minimized),
        ):
            slot = getattr(events, event_name, None)
            if slot is not None:
                try:
                    slot += handler
                except Exception:
                    logger.debug("Unable to subscribe to pywebview %s event", event_name, exc_info=True)
        if self._state_store is not None:
            shown = getattr(events, "shown", None)
            if shown is not None:
                try:
                    shown += lambda *args, key=kind, target=window: self.capture_window_geometry(key, target)
                except Exception:
                    logger.debug("Unable to subscribe to pywebview shown geometry capture", exc_info=True)
            threading.Thread(
                target=self.capture_window_geometry,
                args=(kind, window),
                daemon=True,
                name=f"bdf-studio-{kind}-geometry-capture",
            ).start()

    def capture_window_geometry(self, kind: str, window: Any) -> bool:
        """Merge an exact live public-property read into the normal-frame geometry cache."""
        if _native_window_minimized(window):
            return False
        live = _read_live_window_geometry(window)
        if not live:
            return False
        with self._lock:
            tracked = self._window_geometry.get(id(window))
            if tracked is None:
                return False
            maximized = _native_window_maximized(window)
            if maximized is not None:
                tracked["maximized"] = bool(maximized)
            if not tracked.get("maximized"):
                tracked.update(live)
        self._record_tracked_window(kind, window)
        return True

    def record_all_tracked_window_geometry(self) -> None:
        """Persist event-cached geometry without touching native windows after loop exit."""
        with self._lock:
            tracked = list(self._tracked_windows.values())
        for kind, window in tracked:
            self._record_tracked_window(kind, window)

    def flush_state(self) -> None:
        self.record_all_tracked_window_geometry()
        if self._state_store is not None:
            self._state_store.flush()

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

    def _handle_main_window_closed(self) -> None:
        with self._lock:
            self._shutting_down = True
        self.close_all_subwindows(shutdown=True)

    def shutdown(self) -> None:
        """Idempotently finish shell-owned teardown without reopening the close handshake."""
        with self._lock:
            self._shutting_down = True
        self.close_all_subwindows(shutdown=True)
        self.flush_state()

    def attach_main_window(self, window: Any, initial_geometry: dict[str, Any] | None = None) -> None:
        with self._lock:
            self._main_window = window
        self._track_window_geometry("main", window, initial_geometry)
        _attach_dark_titlebar(window)
        events = getattr(window, "events", None)
        if events is not None and hasattr(events, "closing"):
            events.closing += self._handle_main_window_closing
        if events is not None and hasattr(events, "closed"):
            events.closed += self._handle_main_window_closed

    def _dialog_options(self, options: dict[str, Any] | None) -> tuple[str, bool, str, tuple[str, ...]]:
        payload = options if isinstance(options, dict) else {}
        directory = str(payload.get("directory") or "").strip()[:4096]
        save_filename = str(payload.get("save_filename") or payload.get("saveFilename") or "").strip()[:255]
        allow_multiple = bool(payload.get("allow_multiple", payload.get("allowMultiple", False)))
        file_types = tuple(normalize_dialog_file_types(payload.get("file_types", payload.get("fileTypes"))))
        return directory, allow_multiple, save_filename, file_types

    def _create_file_dialog(self, dialog_type: int, options: dict[str, Any] | None, *, window: Any | None = None) -> dict[str, Any]:
        target = window
        if target is None:
            with self._lock:
                target = self._main_window
        method = getattr(target, "create_file_dialog", None) if target is not None else None
        if not callable(method):
            return {"ok": False, "canceled": False, "paths": [], "error": "current native window does not support file dialogs"}
        directory, allow_multiple, save_filename, file_types = self._dialog_options(options)
        try:
            args = (
                dialog_type,
            )
            kwargs = {
                "directory": directory,
                "allow_multiple": allow_multiple,
                "save_filename": save_filename,
                "file_types": file_types,
            }
            handled, result = _invoke_file_dialog_on_gui_thread(
                target,
                method,
                *args,
                **kwargs,
            )
            if not handled:
                result = method(*args, **kwargs)
        except Exception as exc:
            logger.exception("Native desktop file dialog failed")
            return {"ok": False, "canceled": False, "paths": [], "error": str(exc)}
        paths = dialog_paths(result)
        return {
            "ok": True,
            "canceled": not paths,
            "paths": paths,
            "path": paths[0] if paths else None,
        }

    def _file_dialog_type(self, name: str, fallback: int) -> int:
        webview_module = getattr(self, "_webview", None)
        enum = getattr(webview_module, "FileDialog", None) if webview_module is not None else None
        value = getattr(enum, name, fallback)
        try:
            return int(value)
        except (TypeError, ValueError):
            return fallback

    def open_file_dialog(self, options: dict[str, Any] | None = None, *, window: Any | None = None) -> dict[str, Any]:
        return self._create_file_dialog(self._file_dialog_type("OPEN", 10), options, window=window)

    def open_folder_dialog(self, options: dict[str, Any] | None = None, *, window: Any | None = None) -> dict[str, Any]:
        return self._create_file_dialog(self._file_dialog_type("FOLDER", 20), options, window=window)

    def save_file_dialog(self, options: dict[str, Any] | None = None, *, window: Any | None = None) -> dict[str, Any]:
        return self._create_file_dialog(self._file_dialog_type("SAVE", 30), options, window=window)

    def reveal_path(self, path: str) -> dict[str, Any]:
        try:
            return reveal_in_file_manager(path)
        except Exception as exc:
            return {"ok": False, "path": str(path or ""), "error": str(exc)}

    def _evaluate_close_hook(self, window: Any) -> bool:
        ready_event = getattr(getattr(window, "events", None), "_pywebviewready", None)
        if ready_event is not None and hasattr(ready_event, "is_set") and not ready_event.is_set():
            return False
        result: dict[str, Any] = {}

        def evaluate() -> None:
            try:
                result["value"] = window.evaluate_js(
                    "Boolean((window.__bdfStudioCloseRequested && window.__bdfStudioCloseRequested()) || (window.__openaceCloseRequested && window.__openaceCloseRequested()))"
                )
            except Exception as exc:
                result["error"] = exc

        thread = threading.Thread(target=evaluate, daemon=True, name="bdf-studio-close-hook-evaluate")
        thread.start()
        thread.join(timeout=5.0)
        if thread.is_alive():
            logger.warning("Desktop close-request hook timed out; allowing native close fallback")
            return False
        if "error" in result:
            logger.debug("Desktop close-request hook could not be evaluated: %s", result["error"])
            return False
        return bool(result.get("value"))

    def _request_close_decision(self, window: Any, generation: int) -> None:
        hook_accepted = self._evaluate_close_hook(window)
        with self._lock:
            # A hung/failed evaluate_js fallback must not overrule a user who already
            # cancelled or confirmed the in-page close dialog while evaluation was in flight.
            if (
                self._close_confirmed
                or self._shutting_down
                or not self._close_request_active
                or generation != self._close_request_generation
            ):
                return
        if not hook_accepted:
            self.resolve_close_request("close")

    def _handle_main_window_closing(self) -> bool | None:
        with self._lock:
            if self._close_confirmed or self._shutting_down:
                return None
            if self._close_request_active:
                # A renderer crash or failed bridge resolution must not wedge the native
                # window forever. After a conservative grace period, retry the handshake;
                # if the hook is truly unavailable its own timeout falls back to closing.
                if time.monotonic() - self._close_request_started_at < 12.0:
                    return False
                self._close_request_active = False
            self._close_request_generation += 1
            generation = self._close_request_generation
            self._close_request_active = True
            self._close_request_started_at = time.monotonic()
            window = self._main_window
        if window is None:
            return None
        threading.Thread(
            target=self._request_close_decision,
            args=(window, generation),
            daemon=True,
            name="bdf-studio-close-request",
        ).start()
        return False

    def request_programmatic_close(self, window: Any | None) -> dict[str, Any] | None:
        """Route a frameless close-button click through the main-window close handshake.

        Native titlebar/taskbar closes enter ``_handle_main_window_closing`` through the
        platform close event. Programmatic ``destroy()`` does not reliably pass through the
        same veto path on every pywebview backend (notably Cocoa), so the custom chrome close
        button explicitly uses the same cancel/re-enter handshake before destruction.
        """
        with self._lock:
            is_main = window is not None and window is self._main_window
        if not is_main:
            return None
        decision = self._handle_main_window_closing()
        if decision is False:
            return {"ok": True, "close_requested": True, "closed": False, "frameless": self.frameless}
        return None

    def resolve_close_request(self, action: str) -> dict[str, Any]:
        normalized = str(action or "").strip().lower()
        if normalized in {"exit_without_saving", "discard"}:
            normalized = "exit"
        if normalized not in {"close", "exit", "cancel"}:
            return {"ok": False, "error": f"unsupported close action: {action!r}"}
        if normalized == "cancel":
            with self._lock:
                self._close_request_generation += 1
                self._close_request_active = False
            return {"ok": True, "cancelled": True}
        with self._lock:
            self._close_request_generation += 1
            self._close_confirmed = True
            self._close_request_active = False
            window = self._main_window
        if window is None:
            with self._lock:
                self._close_confirmed = False
            return {"ok": False, "error": "main native window is not attached"}
        destroy = getattr(window, "destroy", None)
        if not callable(destroy):
            with self._lock:
                self._close_confirmed = False
            return {"ok": False, "error": "main native window does not support close"}
        try:
            destroy()
        except Exception as exc:
            with self._lock:
                self._close_confirmed = False
            return {"ok": False, "error": str(exc)}
        return {"ok": True, "closed": True, "action": normalized}

    def capabilities(self) -> dict[str, Any]:
        with self._lock:
            return {
                "desktop_mode": True,
                "backend": "pywebview",
                "supports_subwindows": True,
                "frameless": self.frameless,
                "window_chrome": self.window_chrome,
                "window_state_persistence": self._state_store is not None,
                "native_file_dialogs": True,
                "dirty_close_guard": True,
                "restore_subwindows": bool(
                    self.restore_subwindows
                    and self._state_store is not None
                    and self._state_store.restore_subwindows_enabled()
                ),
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

    def restore_open_subwindows(self) -> list[str]:
        """Recreate child windows recorded open at the previous desktop-shell exit."""
        if self._state_store is None or not self.restore_subwindows:
            return []
        if not self._state_store.restore_subwindows_enabled():
            return []
        with self._lock:
            if self._restored_subwindows or self._shutting_down:
                return []
            self._restored_subwindows = True
        open_states = self._state_store.open_subwindows()
        restored: list[str] = []
        for kind in SUBWINDOW_SPECS:
            with self._lock:
                if self._shutting_down:
                    break
            state = open_states.get(kind)
            if not state:
                continue
            try:
                result = self.open_window(kind, project_id=state.get("project_id"))
                if result.get("created"):
                    restored.append(kind)
            except Exception:
                logger.exception("Unable to restore desktop %s subwindow", kind)
        if restored:
            logger.info("Restored desktop subwindows: %s", ", ".join(restored))
        return restored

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
                if self._state_store is not None:
                    self._state_store.record_subwindow_open(normalized, True, project_id=project_id)
                self._bring_to_front(existing)
                return {
                    "ok": True,
                    "kind": normalized,
                    "created": False,
                    "url": url,
                    "open_windows": sorted(self._subwindows.keys()),
                }

        min_width, min_height = spec["min_size"]
        geometry = self.creation_geometry(
            normalized,
            default_width=spec["width"],
            default_height=spec["height"],
            min_width=min_width,
            min_height=min_height,
        )
        child = self.create_window(
            title=spec["title"],
            url=url,
            width=geometry["width"],
            height=geometry["height"],
            x=geometry["x"],
            y=geometry["y"],
            maximized=geometry["maximized"],
            min_size=spec["min_size"],
            background_color="#101115",
        )
        self._track_window_geometry(normalized, child, geometry)
        _attach_dark_titlebar(child)
        with self._lock:
            self._subwindows[normalized] = child
            self._subwindow_urls[normalized] = url
        if self._state_store is not None:
            self._state_store.record_subwindow_open(normalized, True, project_id=project_id)

        events = getattr(child, "events", None)
        if events is not None and hasattr(events, "closing"):
            def _on_closing(*_args: Any, key: str = normalized, target: Any = child) -> None:
                with self._lock:
                    current = self._subwindows.get(key) is target
                    shutting_down = self._shutting_down
                if current and not shutting_down and self._state_store is not None:
                    self._record_tracked_window(key, target)
                    self._state_store.record_subwindow_open(key, False)

            events.closing += _on_closing
        if events is not None and hasattr(events, "closed"):
            def _on_closed(*_args: Any, key: str = normalized, target: Any = child) -> None:
                removed = False
                with self._lock:
                    if self._subwindows.get(key) is target:
                        self._subwindows.pop(key, None)
                        self._subwindow_urls.pop(key, None)
                        removed = True
                    shutting_down = self._shutting_down
                if removed:
                    self._record_tracked_window(key, target)
                    self._untrack_window(target)
                    if self._state_store is not None and not shutting_down:
                        self._state_store.record_subwindow_open(key, False)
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

    def record_window_project(self, kind: str, project_id: str) -> dict[str, Any]:
        """Persist the live subwindow's project association without navigating it."""
        normalized = str(kind or "").strip().lower()
        if normalized not in SUBWINDOW_SPECS:
            raise ValueError(f"unsupported subwindow kind: {kind!r}")
        cleaned_project_id = str(project_id or "").strip()
        if not cleaned_project_id:
            raise ValueError("subwindow project association requires a non-empty project id")
        url = self.subwindow_url(normalized, project_id=cleaned_project_id)
        with self._lock:
            child = self._subwindows.get(normalized)
            if child is None:
                return {
                    "ok": True,
                    "kind": normalized,
                    "updated": False,
                    "open_windows": sorted(self._subwindows.keys()),
                }
            self._subwindow_urls[normalized] = url
            if self._state_store is not None:
                self._state_store.record_subwindow_open(normalized, True, project_id=cleaned_project_id)
        return {
            "ok": True,
            "kind": normalized,
            "updated": True,
            "url": url,
            "open_windows": self.open_kinds(),
        }

    def close_window(self, kind: str) -> dict[str, Any]:
        normalized = str(kind or "").strip().lower()
        with self._lock:
            child = self._subwindows.get(normalized)
        if child is None:
            self._publish_windows()
            return {"ok": True, "kind": normalized, "closed": False, "open_windows": self.open_kinds()}

        self._record_tracked_window(normalized, child)
        destroy = getattr(child, "destroy", None)
        if not callable(destroy):
            self._publish_windows()
            return {
                "ok": False,
                "kind": normalized,
                "closed": False,
                "error": "native subwindow does not support close",
                "open_windows": self.open_kinds(),
            }

        close_error: Exception | None = None
        try:
            destroy()
        except Exception as exc:
            close_error = exc

        if close_error is not None:
            with self._lock:
                still_managed = self._subwindows.get(normalized) is child
            if still_managed:
                if self._state_store is not None:
                    self._state_store.record_subwindow_open(normalized, True)
                self._publish_windows()
                return {
                    "ok": False,
                    "kind": normalized,
                    "closed": False,
                    "error": str(close_error)[:240] or close_error.__class__.__name__,
                    "open_windows": self.open_kinds(),
                }

        with self._lock:
            current = self._subwindows.get(normalized)
            if current is child:
                self._subwindows.pop(normalized, None)
                self._subwindow_urls.pop(normalized, None)
                removed = True
            elif current is None:
                self._subwindow_urls.pop(normalized, None)
                removed = True
            else:
                removed = False
        if removed:
            self._untrack_window(child)
            if self._state_store is not None:
                self._state_store.record_subwindow_open(normalized, False)
        self._publish_windows()
        return {"ok": True, "kind": normalized, "closed": removed, "open_windows": self.open_kinds()}

    def close_all_subwindows(self, *, shutdown: bool = False) -> None:
        if shutdown:
            with self._lock:
                self._shutting_down = True
        with self._lock:
            items = list(self._subwindows.items())
            self._subwindows.clear()
            self._subwindow_urls.clear()
        for kind, child in items:
            self._record_tracked_window(kind, child)
            self._untrack_window(child)
            if self._state_store is not None and not shutdown:
                self._state_store.record_subwindow_open(kind, False)
            if hasattr(child, "destroy"):
                try:
                    child.destroy()
                except Exception:
                    pass
        if items:
            self._publish_windows()

    def set_title(self, title: str) -> dict[str, Any]:
        clean = str(title or "BDF Studio").strip() or "BDF Studio"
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
    print(f"[BDF Studio] {reason}; falling back to browser server mode.")
    server_args = ["--host", host, "--port", str(port)]
    if open_browser:
        server_args.append("--open-browser")
    server_app.run(server_args)
    return 0


def _main_inner(args: argparse.Namespace, log_path: Path) -> int:
    if args.web or env_get("BDF_STUDIO_WEB") == "1":
        return _fallback_to_web("Web mode requested", args.host, args.port, args.open_browser)

    if not _has_graphical_display():
        return _fallback_to_web("No graphical display detected", args.host, args.port, args.open_browser)

    webview = _load_webview()
    if webview is None:
        logger.warning("pywebview is unavailable; falling back to browser mode with auto-open enabled")
        return _fallback_to_web("pywebview is not installed (install with `pip install -e .[desktop]`)", args.host, args.port, open_browser=True)

    connect = _connect_host(args.host)
    frameless = frameless_chrome_enabled(args.native_frame)
    base_url = _format_base_url(connect, args.port)
    state_store = DesktopStateStore(desktop_state_path())
    restore_children = restore_subwindows_enabled(getattr(args, "no_restore_subwindows", False))
    manager: DesktopWindowManager | None = None
    server: uvicorn.Server | None = None
    server_thread: threading.Thread | None = None
    startup_error: Exception | None = None

    def build_manager(url: str) -> DesktopWindowManager:
        return DesktopWindowManager(
            url,
            server_app.event_bus,
            webview_module=webview,
            frameless=frameless,
            state_store=state_store,
            screens_provider=lambda: _webview_screens(webview),
            restore_subwindows=restore_children,
            security_token=str(getattr(webview, "token", "") or "") or None,
        )

    try:
        listen_port = _resolve_listen_port(args.host, args.port, strict_port=args.strict_port)
        base_url = _format_base_url(connect, listen_port)
        manager = build_manager(base_url)
        server_app.set_desktop_window_manager(manager)

        config = uvicorn.Config(server_app.app, host=args.host, port=listen_port, log_level="warning", timeout_keep_alive=30)
        server = uvicorn.Server(config)
        server_thread = threading.Thread(target=server.run, daemon=True, name="bdf-desktop-server")
        server_thread.start()
        write_loopback_discovery(args.host, listen_port)
        logger.info("BDF Studio desktop backend starting on %s (chrome=%s)", base_url, manager.window_chrome)
    except Exception as exc:
        startup_error = exc
        logger.exception("BDF Studio desktop backend failed before the main window opened")
        if manager is None:
            manager = build_manager(base_url)
            server_app.set_desktop_window_manager(manager)

    navigation_thread: threading.Thread | None = None
    try:
        initial_html = (
            desktop_splash_html()
            if startup_error is None
            else desktop_error_html(str(startup_error), log_path)
        )
        main_geometry = manager.creation_geometry(
            "main",
            default_width=1440,
            default_height=900,
            min_width=1060,
            min_height=680,
        )
        main_window = manager.create_window(
            title="BDF Studio",
            html=initial_html,
            width=main_geometry["width"],
            height=main_geometry["height"],
            x=main_geometry["x"],
            y=main_geometry["y"],
            maximized=main_geometry["maximized"],
            min_size=(1060, 680),
            background_color="#070b12",
        )
        manager.attach_main_window(main_window, initial_geometry=main_geometry)
        if startup_error is None and server_thread is not None:
            app_url = manager.main_window_url()
            navigation_thread = threading.Thread(
                target=_navigate_to_app_when_ready,
                args=(main_window, app_url, server_thread, base_url, log_path),
                kwargs={"on_ready": manager.restore_open_subwindows},
                daemon=True,
                name="bdf-desktop-navigation",
            )
            navigation_thread.start()
        webview.start(**_webview_start_kwargs(webview, debug=args.debug, icon_path=desktop_icon_path()))
    finally:
        if navigation_thread is not None:
            navigation_thread.join(timeout=1.0)
        manager.shutdown()
        server_app.set_desktop_window_manager(None)
        if server is not None:
            server.should_exit = True
        if server_thread is not None:
            server_thread.join(timeout=12.0)
        clear_loopback_discovery()
        logger.info("BDF Studio desktop backend stopped")
    return 0


def main(argv: list[str] | None = None) -> int:
    configure_utf8_stdio()
    parser = argparse.ArgumentParser(prog="bdf-desktop")
    parser.add_argument("--host", default=env_get("BDF_STUDIO_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(env_get("BDF_STUDIO_PORT", "8787")))
    parser.add_argument("--strict-port", action="store_true")
    parser.add_argument("--web", action="store_true", help="run plain web server instead of desktop WebView")
    parser.add_argument("--native-frame", action="store_true", help="use the native OS titlebar instead of frameless BDF Studio chrome")
    parser.add_argument("--no-restore-subwindows", action="store_true", help="do not reopen subwindows that were open when desktop mode last exited")
    parser.add_argument("--console", action="store_true", help="mirror runtime logs to the current console for diagnostics")
    parser.add_argument("--open-browser", action="store_true")
    parser.add_argument("--debug", action="store_true")
    args, _ = parser.parse_known_args(argv)

    stderr_is_console = False
    try:
        stderr_is_console = bool(sys.stderr is not None and sys.stderr.isatty())
    except Exception:
        stderr_is_console = False
    console_logging = bool(args.console or args.debug or stderr_is_console)
    with configure_desktop_logging(console=console_logging) as log_session:
        logger.info("BDF Studio desktop launcher starting; runtime log: %s", log_session.log_path)
        try:
            return _main_inner(args, log_session.log_path)
        except Exception:
            logger.exception("BDF Studio desktop launcher failed")
            raise


if __name__ == "__main__":
    raise SystemExit(main())
