"""Rotating UTF-8 runtime logging for the desktop shell."""
from __future__ import annotations

import re

import io
import logging
import os
import subprocess
import sys
import threading
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

from bdf_studio.core.platform_utils import env_get, is_windows

DEFAULT_LOG_MAX_BYTES = 2 * 1024 * 1024
DEFAULT_LOG_BACKUP_COUNT = 4
LOG_FORMAT = "%(asctime)s %(levelname)s [%(process)d/%(threadName)s] %(name)s: %(message)s"


def default_data_dir() -> Path:
    """Return BDF Studio's configured data directory using the same environment contract as the server."""
    root = Path(__file__).resolve().parents[2]
    return Path(env_get("BDF_STUDIO_DATA_DIR") or (root / "data")).expanduser().resolve()


def desktop_log_path(data_dir: str | Path | None = None) -> Path:
    """Return the canonical rotating desktop runtime log path."""
    base = Path(data_dir) if data_dir is not None else default_data_dir()
    return base / "logs" / "bdf-studio.log"


class _StreamToLogger(io.TextIOBase):
    """Line-buffered stdout/stderr replacement that mirrors optionally and logs UTF-8 text safely."""

    def __init__(self, logger: logging.Logger, level: int, mirror: Any | None = None) -> None:
        super().__init__()
        self._logger = logger
        self._level = level
        self._mirror = mirror
        self._buffer = ""
        self._lock = threading.RLock()

    @property
    def encoding(self) -> str:
        return "utf-8"

    def writable(self) -> bool:
        return True

    def write(self, data: str) -> int:
        if not isinstance(data, str):
            data = str(data)
        if self._mirror is not None:
            try:
                self._mirror.write(data)
            except Exception:
                pass
        with self._lock:
            self._buffer += data
            while "\n" in self._buffer:
                line, self._buffer = self._buffer.split("\n", 1)
                line = line.rstrip("\r")
                if line:
                    try:
                        self._logger.log(self._level, line)
                    except Exception:
                        pass
        return len(data)

    def flush(self) -> None:
        if self._mirror is not None:
            try:
                self._mirror.flush()
            except Exception:
                pass

    def flush_buffer(self) -> None:
        with self._lock:
            line = self._buffer.rstrip("\r")
            self._buffer = ""
        if line:
            try:
                self._logger.log(self._level, line)
            except Exception:
                pass

    def isatty(self) -> bool:
        if self._mirror is None:
            return False
        try:
            return bool(self._mirror.isatty())
        except Exception:
            return False

    def fileno(self) -> int:
        if self._mirror is not None:
            return int(self._mirror.fileno())
        raise io.UnsupportedOperation("captured desktop log stream has no file descriptor")


class DesktopLoggingSession:
    """Owned logging session; restoring streams/handlers on close keeps tests and embedding safe."""

    def __init__(
        self,
        log_path: str | Path,
        *,
        console: bool = False,
        max_bytes: int = DEFAULT_LOG_MAX_BYTES,
        backup_count: int = DEFAULT_LOG_BACKUP_COUNT,
        redirect_stdio: bool = True,
    ) -> None:
        self.log_path = Path(log_path)
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        self._closed = False
        self._root_logger = logging.getLogger()
        self._previous_root_level = self._root_logger.level
        self._original_stdout = sys.stdout
        self._original_stderr = sys.stderr
        self._original_excepthook = sys.excepthook
        self._original_threading_excepthook = getattr(threading, "excepthook", None)
        self._stdout_capture: _StreamToLogger | None = None
        self._stderr_capture: _StreamToLogger | None = None

        formatter = logging.Formatter(LOG_FORMAT)
        self.file_handler = RotatingFileHandler(
            self.log_path,
            maxBytes=max(1, int(max_bytes)),
            backupCount=max(0, int(backup_count)),
            encoding="utf-8",
            errors="replace",
        )
        self.file_handler.setFormatter(formatter)
        self.file_handler.setLevel(logging.INFO)
        self._root_logger.addHandler(self.file_handler)
        if self._root_logger.level > logging.INFO or self._root_logger.level == logging.NOTSET:
            self._root_logger.setLevel(logging.INFO)

        self.console_handler: logging.StreamHandler | None = None
        if console:
            mirror_stream = self._original_stderr if self._original_stderr is not None else self._original_stdout
            if mirror_stream is not None:
                self.console_handler = logging.StreamHandler(mirror_stream)
                self.console_handler.setFormatter(logging.Formatter("%(levelname)s %(name)s: %(message)s"))
                self.console_handler.setLevel(logging.INFO)
                self._root_logger.addHandler(self.console_handler)

        if redirect_stdio:
            stdout_mirror = self._original_stdout if console else None
            stderr_mirror = self._original_stderr if console else None
            self._stdout_capture = _StreamToLogger(logging.getLogger("bdf_studio.stdout"), logging.INFO, stdout_mirror)
            self._stderr_capture = _StreamToLogger(logging.getLogger("bdf_studio.stderr"), logging.ERROR, stderr_mirror)
            sys.stdout = self._stdout_capture
            sys.stderr = self._stderr_capture

        def excepthook(exc_type, exc_value, exc_traceback) -> None:
            logging.getLogger("bdf_studio.desktop").critical(
                "Uncaught exception", exc_info=(exc_type, exc_value, exc_traceback)
            )

        def thread_excepthook(args) -> None:
            logging.getLogger("bdf_studio.desktop").critical(
                "Uncaught exception in thread %s",
                getattr(getattr(args, "thread", None), "name", "unknown"),
                exc_info=(args.exc_type, args.exc_value, args.exc_traceback),
            )

        sys.excepthook = excepthook
        if hasattr(threading, "excepthook"):
            threading.excepthook = thread_excepthook

    def __enter__(self) -> DesktopLoggingSession:
        return self

    def __exit__(self, *_exc) -> None:
        self.close()

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self._stdout_capture is not None:
            self._stdout_capture.flush_buffer()
        if self._stderr_capture is not None:
            self._stderr_capture.flush_buffer()
        sys.stdout = self._original_stdout
        sys.stderr = self._original_stderr
        sys.excepthook = self._original_excepthook
        if hasattr(threading, "excepthook") and self._original_threading_excepthook is not None:
            threading.excepthook = self._original_threading_excepthook
        self._root_logger.removeHandler(self.file_handler)
        if self.console_handler is not None:
            self._root_logger.removeHandler(self.console_handler)
            self.console_handler.close()
        self.file_handler.flush()
        self.file_handler.close()
        self._root_logger.setLevel(self._previous_root_level)


def configure_desktop_logging(
    log_path: str | Path | None = None,
    *,
    data_dir: str | Path | None = None,
    console: bool = False,
    max_bytes: int = DEFAULT_LOG_MAX_BYTES,
    backup_count: int = DEFAULT_LOG_BACKUP_COUNT,
    redirect_stdio: bool = True,
) -> DesktopLoggingSession:
    """Create the canonical rotating desktop log session."""
    return DesktopLoggingSession(
        log_path or desktop_log_path(data_dir),
        console=console,
        max_bytes=max_bytes,
        backup_count=backup_count,
        redirect_stdio=redirect_stdio,
    )


def read_log_tail(path: str | Path, *, max_bytes: int = 64 * 1024) -> dict[str, Any]:
    """Read the tail of a UTF-8 log without loading or pinning the whole rotating file."""
    raw_text = str(path)
    if "\x00" in raw_text:
        raise ValueError("log path contains invalid null character")
    target = Path(path)
    result: dict[str, Any] = {
        "path": str(target),
        "exists": False,
        "size_bytes": 0,
        "truncated": False,
        "content": "",
    }
    try:
        size = target.stat().st_size
    except OSError:
        return result
    result["exists"] = True
    result["size_bytes"] = size
    read_size = min(size, max(1, int(max_bytes)))
    with target.open("rb") as handle:
        handle.seek(max(0, size - read_size))
        raw = handle.read(read_size)
    result["truncated"] = size > read_size
    text = raw.decode("utf-8", errors="replace")
    if result["truncated"] and "\n" in text:
        text = text.split("\n", 1)[1]
    text = re.sub(r"([?&]token=)[^&\s]+", lambda m: m.group(1) + "[REDACTED]", text, flags=re.IGNORECASE)
    text = re.sub(r"(X-BDF-Studio-Token\s*[:=]\s*)[^\s,]+", lambda m: m.group(1) + "[REDACTED]", text, flags=re.IGNORECASE)
    try:
        home_str = str(Path.home())
        if home_str and len(home_str) > 3:
            text = text.replace(home_str, "~")
            text = text.replace(home_str.replace("\\", "/"), "~")
    except Exception:
        pass
    result["content"] = text
    return result


def open_directory_in_file_manager(path: str | Path) -> None:
    """Open an existing directory in the platform file manager without a shell command string."""
    target = Path(path)
    target.mkdir(parents=True, exist_ok=True)
    if is_windows():
        os.startfile(str(target))  # type: ignore[attr-defined]
        return
    command = "open" if sys.platform == "darwin" else "xdg-open"
    subprocess.Popen(
        [command, str(target)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
