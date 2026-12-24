"""Loopback service discovery shared by first-party CLI and MCP clients."""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

from bdf_studio.core.platform_utils import atomic_write_text, env_get, read_text_shared

DEFAULT_BDF_STUDIO_PORT = 8787


def _valid_port(value: object) -> int | None:
    try:
        port = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return port if 1 <= port <= 65535 else None


def runtime_discovery_path() -> Path:
    """Return the per-data-dir runtime file describing the active local server."""
    default_data = Path(__file__).resolve().parents[2] / "data"
    data_dir = Path(env_get("BDF_STUDIO_DATA_DIR", str(default_data))).expanduser().resolve()
    return data_dir / "runtime" / "server.json"


def _pid_running(pid: object) -> bool:
    """Return whether a discovery-record pid still names a live local process."""
    try:
        numeric = int(pid)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return False
    if numeric <= 0:
        return False
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.GetExitCodeProcess.restype = wintypes.BOOL
        kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        process_query_limited_information = 0x1000
        still_active = 259
        handle = kernel32.OpenProcess(process_query_limited_information, False, numeric)
        if not handle:
            return False
        try:
            exit_code = wintypes.DWORD(0)
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                return False
            return int(exit_code.value) == still_active
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(numeric, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def write_loopback_discovery(host: str, port: int) -> Path | None:
    """Publish a loopback-compatible server port for sibling CLI/MCP processes."""
    if host not in {"127.0.0.1", "localhost", "0.0.0.0", "::"}:
        return None
    path = runtime_discovery_path()
    payload = {
        "pid": os.getpid(),
        "host": host,
        "port": int(port),
        "updated_at": time.time(),
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(path, json.dumps(payload, separators=(",", ":")) + "\n")
    return path


def clear_loopback_discovery() -> None:
    """Remove this process's discovery record without deleting a newer server's record."""
    path = runtime_discovery_path()
    try:
        payload = json.loads(read_text_shared(path, encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return
    if isinstance(payload, dict) and payload.get("pid") == os.getpid():
        path.unlink(missing_ok=True)


def loopback_server_base_url() -> str:
    """Return the best loopback base URL for the active locally started server.

    Explicit BDF_STUDIO_PORT wins when configured.
    When the server was started with a command-line --port instead, sibling CLI/MCP
    processes use the small per-data-dir runtime discovery file written by bdf-server.
    """
    explicit = _valid_port(env_get("BDF_STUDIO_PORT"))
    if explicit is not None:
        return f"http://127.0.0.1:{explicit}"
    try:
        raw_payload = json.loads(read_text_shared(runtime_discovery_path(), encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        raw_payload = {}
    payload = raw_payload if isinstance(raw_payload, dict) else {}
    discovered = _valid_port(payload.get("port")) if _pid_running(payload.get("pid")) else None
    return f"http://127.0.0.1:{discovered or DEFAULT_BDF_STUDIO_PORT}"


def loopback_request_headers(extra: dict[str, str] | None = None) -> dict[str, str]:
    """Build JSON headers for loopback CLI/MCP requests, attaching API auth when configured."""
    headers: dict[str, str] = {"Content-Type": "application/json"}
    token = (env_get("BDF_STUDIO_API_TOKEN", "") or "").strip()
    if token:
        headers["X-BDF-Studio-Token"] = token
    if extra:
        headers.update(extra)
    return headers
