"""Cancellation-aware local engine subprocess execution."""
from __future__ import annotations

import math
import os
import signal
import subprocess
import threading
import time
from typing import Any

from bdf_studio.core.platform_utils import is_windows, subprocess_no_window_kwargs


class JobCancelled(Exception):
    """Raised when a render job cancellation reaches its engine subprocess."""


class CancellationToken:
    def __init__(self) -> None:
        self._event = threading.Event()
        self._lock = threading.Lock()
        self._processes: set[subprocess.Popen] = set()

    @property
    def cancelled(self) -> bool:
        return self._event.is_set()

    def cancel(self) -> None:
        self._event.set()
        with self._lock:
            processes = list(self._processes)
        for process in processes:
            terminate_process_tree(process)

    def register(self, process: subprocess.Popen) -> None:
        with self._lock:
            self._processes.add(process)
        if self.cancelled:
            terminate_process_tree(process)

    def unregister(self, process: subprocess.Popen) -> None:
        with self._lock:
            self._processes.discard(process)


def _resolve_posix_pgid(process: subprocess.Popen) -> int | None:
    if is_windows():
        return None
    own_pgid = os.getpgrp()
    try:
        pgid = os.getpgid(process.pid)
    except (ProcessLookupError, PermissionError, OSError):
        pgid = process.pid
    if not pgid or pgid == own_pgid:
        return None
    return pgid


def _pgid_alive(pgid: int | None) -> bool:
    if pgid is None:
        return False
    try:
        os.killpg(pgid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def _killpg_quiet(pgid: int | None, sig: int) -> None:
    if pgid is None:
        return
    try:
        os.killpg(pgid, sig)
    except (ProcessLookupError, PermissionError, OSError):
        pass


def _close_process_pipes(process: subprocess.Popen) -> None:
    for stream_name in ("stdin", "stdout", "stderr"):
        stream = getattr(process, stream_name, None)
        if stream is None:
            continue
        try:
            stream.close()
        except Exception:
            pass


def _wait_quiet(process: subprocess.Popen, timeout: float) -> None:
    wait_fn = getattr(process, "wait", None)
    if callable(wait_fn):
        try:
            wait_fn(timeout=timeout)
        except subprocess.TimeoutExpired:
            pass


def terminate_process_tree(process: subprocess.Popen) -> None:
    pgid = _resolve_posix_pgid(process)
    if process.poll() is not None:
        if is_windows():
            try:
                subprocess.run(
                    ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=5,
                    check=False,
                    **subprocess_no_window_kwargs(),
                )
            except (OSError, subprocess.SubprocessError):
                pass
        elif _pgid_alive(pgid):
            _killpg_quiet(pgid, signal.SIGKILL)
        return

    if is_windows():
        taskkill_ran = False
        try:
            subprocess.run(
                ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=5,
                check=False,
                **subprocess_no_window_kwargs(),
            )
            taskkill_ran = True
        except (OSError, subprocess.SubprocessError):
            pass
        if taskkill_ran:
            _wait_quiet(process, 1.0)
            if process.poll() is not None:
                return
    try:
        if is_windows():
            process.terminate()
        elif pgid is not None:
            os.killpg(pgid, signal.SIGTERM)
        else:
            process.terminate()
    except (ProcessLookupError, PermissionError, OSError):
        try:
            process.terminate()
        except Exception:
            return
    _wait_quiet(process, 2.0)

    post_term_rc = process.poll()
    if not is_windows() and pgid is not None and post_term_rc is not None and _pgid_alive(pgid):
        deadline = time.monotonic() + 0.15
        while _pgid_alive(pgid) and time.monotonic() < deadline:
            time.sleep(0.02)

    if post_term_rc is None or _pgid_alive(pgid):
        try:
            if is_windows():
                process.kill()
            elif pgid is not None:
                os.killpg(pgid, signal.SIGKILL)
            else:
                process.kill()
        except (ProcessLookupError, PermissionError, OSError):
            try:
                process.kill()
            except Exception:
                pass
        if post_term_rc is None:
            # Reap the escalated kill as well as the initial termination path;
            # otherwise a POSIX child remains as a zombie even though it is dead.
            _wait_quiet(process, 1.0)


def popen_kwargs() -> dict:
    if is_windows():
        flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | getattr(subprocess, "CREATE_NO_WINDOW", 0)
        return {"creationflags": flags}
    return {"start_new_session": True}


def run_cancellable(command, token: CancellationToken | None = None, **kwargs) -> subprocess.CompletedProcess:
    if token and token.cancelled:
        raise JobCancelled("render job cancelled")
    timeout = kwargs.pop("timeout", None)
    input_data = kwargs.pop("input", None)
    process = subprocess.Popen(command, **kwargs, **popen_kwargs())
    if token:
        token.register(process)
    done_event = threading.Event()
    comm_state: dict[str, Any] = {"stdout": None, "stderr": None, "exc": None}

    def _communicate() -> None:
        try:
            stdout, stderr = process.communicate(input=input_data)
            comm_state["stdout"] = stdout
            comm_state["stderr"] = stderr
        except BaseException as exc:
            comm_state["exc"] = exc
        finally:
            done_event.set()

    comm_thread = threading.Thread(target=_communicate, daemon=True)
    comm_thread.start()

    try:
        if timeout is not None:
            timeout_val = float(timeout)
            if not math.isfinite(timeout_val) or timeout_val <= 0.0:
                raise ValueError("timeout must be a finite positive number")
            deadline: float | None = time.monotonic() + timeout_val
        else:
            timeout_val = None
            deadline = None
        exited_at: float | None = None
        while not done_event.is_set():
            if token and token.cancelled:
                terminate_process_tree(process)
                done_event.wait(timeout=0.2)
                _close_process_pipes(process)
                raise JobCancelled("render job cancelled")
            now = time.monotonic()
            if deadline is not None and now >= deadline:
                terminate_process_tree(process)
                done_event.wait(timeout=0.2)
                _close_process_pipes(process)
                raise subprocess.TimeoutExpired(
                    command,
                    timeout_val if timeout_val is not None else 0.0,
                    output=comm_state["stdout"],
                    stderr=comm_state["stderr"],
                )
            if process.poll() is not None:
                if exited_at is None:
                    exited_at = now
                elif now - exited_at >= 0.5:
                    terminate_process_tree(process)
                    _close_process_pipes(process)
                    done_event.wait(timeout=0.2)
                    break
            wait_step = 0.05
            if deadline is not None:
                wait_step = min(wait_step, max(0.0, deadline - now))
            done_event.wait(timeout=wait_step)

        if token and token.cancelled:
            raise JobCancelled("render job cancelled")
        if comm_state["exc"] is not None and process.returncode is None:
            raise comm_state["exc"]
        return subprocess.CompletedProcess(
            command,
            process.returncode if process.returncode is not None else 0,
            comm_state["stdout"],
            comm_state["stderr"],
        )
    except BaseException:
        terminate_process_tree(process)
        _close_process_pipes(process)
        raise
    finally:
        if token:
            token.unregister(process)
