from __future__ import annotations

import errno
import logging
import math
import os
import shutil
import subprocess
import tempfile
import threading
import time
import weakref
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from bdf_studio.core.platform_utils import (
    acquire_file_lock,
    env_get,
    find_nvidia_smi,
    is_windows,
    release_file_lock,
    subprocess_no_window_kwargs,
)
from bdf_studio.engines.processes import JobCancelled

logger = logging.getLogger(__name__)


class VRAMBusyError(RuntimeError):
    """Raised when GPU VRAM cannot be reserved within the caller's timeout."""


def _vram_lock_path() -> Path:
    """Return the validated cross-process lock path, creating its parent directory."""
    configured = str(env_get("BDF_STUDIO_VRAM_LOCK_PATH", "") or "").strip()
    lock_path = Path(configured) if configured else Path(tempfile.gettempdir()) / "bdf-studio-vram.lock"
    if not lock_path.is_absolute():
        # A relative path resolves per working directory, so processes would not share the lock.
        raise ValueError(f"BDF_STUDIO_VRAM_LOCK_PATH must be an absolute path, got {configured!r}")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    if lock_path.is_symlink() or (lock_path.exists() and not lock_path.is_file()):
        raise ValueError(f"VRAM lock path must be a regular file, not a link or directory: {lock_path}")
    return lock_path


def _open_vram_lock(lock_path: Path):
    # O_NOFOLLOW (POSIX) closes the gap between the link check above and this open.
    flags = os.O_RDWR | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    return os.fdopen(os.open(lock_path, flags, 0o666), "a+b")


def _acquire_file_lock(
    handle,
    cancel_check: Callable[[], bool] | None = None,
    timeout_s: float | None = None,
) -> None:
    if cancel_check is None and timeout_s is None:
        acquire_file_lock(handle)
        return
    if cancel_check is not None and cancel_check():
        raise JobCancelled("VRAM lock reservation cancelled")
    deadline = (time.monotonic() + max(0.0, float(timeout_s))) if timeout_s is not None else None
    try:
        if os.fstat(handle.fileno()).st_size == 0:
            handle.write(b"\0")
            handle.flush()
    except OSError:
        pass
    if is_windows():
        import msvcrt

        while True:
            if cancel_check is not None and cancel_check():
                raise JobCancelled("VRAM lock reservation cancelled")
            try:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                return
            except OSError as exc:
                if deadline is not None and time.monotonic() >= deadline:
                    raise VRAMBusyError("GPU VRAM is currently busy with another render; retry after it finishes") from exc
                time.sleep(0.05)
    else:
        import fcntl

        while True:
            if cancel_check is not None and cancel_check():
                raise JobCancelled("VRAM lock reservation cancelled")
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                return
            except OSError as exc:
                if exc.errno not in (errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK):
                    raise
                if deadline is not None and time.monotonic() >= deadline:
                    raise VRAMBusyError("GPU VRAM is currently busy with another render; retry after it finishes") from exc
                time.sleep(0.05)


def _release_file_lock(handle) -> None:
    release_file_lock(handle)


def query_nvidia_gpu(index: int | str = 0) -> dict[str, object] | None:
    """Query GPU name/memory without initializing a CUDA context in this process."""
    executable = shutil.which("nvidia-smi") or find_nvidia_smi()
    if not executable:
        return None
    try:
        result = subprocess.run(
            [
                executable,
                "-i",
                str(index),
                "--query-gpu=name,memory.total,memory.free",
                "--format=csv,noheader,nounits",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=3,
            check=False,
            **subprocess_no_window_kwargs(),
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0 or not result.stdout.strip():
        return None
    try:
        name, total_mib, free_mib = result.stdout.splitlines()[0].rsplit(",", 2)
        return {
            "name": name.strip(),
            "total_gb": float(total_mib.strip()) / 1024.0,
            "free_gb": float(free_mib.strip()) / 1024.0,
        }
    except (ValueError, IndexError):
        return None


def nvidia_selector_for_cuda_visible(index: int = 0) -> str | None:
    """Map a CUDA-visible device ordinal to an nvidia-smi selector.

    CUDA_VISIBLE_DEVICES may contain numeric physical indexes or GPU/MIG UUIDs. An
    empty value means no CUDA device is visible. nvidia-smi accepts both numeric
    indexes and UUIDs after ``-i``, so the token can be forwarded without initializing
    CUDA in this orchestrator process.
    """
    spec = os.environ.get("CUDA_VISIBLE_DEVICES")
    if spec is None:
        return str(index)
    tokens = [token.strip() for token in spec.split(",") if token.strip()]
    if not tokens or index < 0 or index >= len(tokens):
        return None
    return tokens[index]


def query_cuda_visible_nvidia_gpu(index: int = 0) -> dict[str, object] | None:
    """Query memory for the physical GPU backing a CUDA-visible device ordinal."""
    selector = nvidia_selector_for_cuda_visible(index)
    if selector is None:
        return None
    return query_nvidia_gpu(selector)


@dataclass
class VRAMReservation:
    engine: str
    estimated_gb: float
    device: str
    acquired_at: float


class VRAMManager:
    """Stage-wise exclusive GPU scheduler for the two large model families.

    The hard invariant is that SoulX-Singer and ACE-Step are never resident together on
    a 12GB consumer card. This process-local implementation provides the orchestration
    boundary; the engine subprocesses are additionally launched only after the previous
    process has exited, so model memory is genuinely released by the OS.
    """

    def __init__(self, budget_gb: float = 12.0):
        default_budget = float(budget_gb)
        if not math.isfinite(default_budget) or default_budget <= 0.0:
            raise ValueError("budget_gb must be a finite positive number")
        raw_env = env_get("BDF_STUDIO_VRAM_BUDGET_GB")
        if raw_env is not None:
            stripped = str(raw_env).strip()
            try:
                parsed_budget = float(stripped)
            except ValueError:
                parsed_budget = float("nan")
            if not math.isfinite(parsed_budget) or parsed_budget <= 0.0:
                logger.warning(
                    "Invalid BDF_STUDIO_VRAM_BUDGET_GB=%r; falling back to %.1f GB",
                    raw_env,
                    default_budget,
                )
                parsed_budget = default_budget
        else:
            parsed_budget = default_budget
        self.budget_gb = parsed_budget
        self._lock = threading.Lock()
        self._active: VRAMReservation | None = None
        self._last_engine: str | None = None
        self._cached_available_gb: float | None = None
        self._cached_available_at: float = 0.0
        self._probe_event: threading.Event | None = None
        self._eviction_hooks: dict[
            str,
            list[tuple[str | None, Callable[[], None], weakref.ReferenceType[Any] | None]],
        ] = {}
        self._external_vram_hints: dict[str, Callable[[], tuple[float, str]]] = {}
        self._external_vram_release_hooks: dict[str, Callable[[], Any]] = {}

    def register_external_vram_hint(
        self,
        name: str,
        provider: Callable[[], tuple[float, str]],
        *,
        release_callback: Callable[[], Any] | None = None,
    ) -> None:
        key = str(name or "").strip()
        if not key:
            raise ValueError("external VRAM hint name must not be empty")
        with self._lock:
            self._external_vram_hints[key] = provider
            if release_callback is not None:
                self._external_vram_release_hooks[key] = release_callback
            else:
                self._external_vram_release_hooks.pop(key, None)

    def unregister_external_vram_hint(self, name: str) -> None:
        key = str(name or "").strip()
        with self._lock:
            self._external_vram_hints.pop(key, None)
            self._external_vram_release_hooks.pop(key, None)

    def register_eviction_hook(
        self,
        engine_family: str,
        callback: Callable[[], None],
        *,
        owner_id: str | None = None,
        owner: Any | None = None,
    ) -> None:
        key = str(engine_family or "").strip()
        if not key:
            raise ValueError("eviction hook engine family must not be empty")
        owner_key = str(owner_id).strip() if owner_id is not None else None
        owner_ref: weakref.ReferenceType[Any] | None = None
        if owner is not None:
            try:
                owner_ref = weakref.ref(owner)
            except TypeError:
                owner_ref = None
        with self._lock:
            entries = self._eviction_hooks.setdefault(key, [])
            for idx, (existing_owner, _cb, _ref) in enumerate(entries):
                if existing_owner == owner_key:
                    entries[idx] = (owner_key, callback, owner_ref)
                    return
            entries.append((owner_key, callback, owner_ref))

    def unregister_eviction_hook(self, engine_family: str, *, owner_id: str | None = None) -> None:
        key = str(engine_family or "").strip()
        owner_key = str(owner_id).strip() if owner_id is not None else None
        with self._lock:
            if owner_key is None:
                self._eviction_hooks.pop(key, None)
                return
            entries = self._eviction_hooks.get(key)
            if not entries:
                return
            remaining = [entry for entry in entries if entry[0] != owner_key]
            if remaining:
                self._eviction_hooks[key] = remaining
            else:
                self._eviction_hooks.pop(key, None)

    def evict_other_engines(
        self,
        keep_family: str | None = None,
        *,
        keep_owner: str | None = None,
    ) -> list[str]:
        """Invoke resident eviction hooks for other engine families or other owners."""
        keep_owner_key = str(keep_owner).strip() if keep_owner is not None else None
        with self._lock:
            targets: list[tuple[str, str | None, Callable[[], None], bool]] = []
            for name, entries in self._eviction_hooks.items():
                for owner_key, callback, owner_ref in entries:
                    owner_dead = owner_ref is not None and owner_ref() is None
                    different_family = keep_family is None or name != keep_family
                    different_owner = (
                        keep_owner_key is not None
                        and owner_key is not None
                        and owner_key != keep_owner_key
                    )
                    if owner_dead or different_family or different_owner:
                        targets.append((name, owner_key, callback, owner_dead))
        evicted: list[str] = []
        seen: set[str] = set()
        for name, _owner_key, callback, _owner_dead in targets:
            try:
                callback()
                if name not in seen:
                    seen.add(name)
                    evicted.append(name)
            except Exception as exc:
                logger.warning("VRAM eviction hook for %s failed: %s", name, exc)
        with self._lock:
            for name in list(self._eviction_hooks):
                alive = [
                    entry
                    for entry in self._eviction_hooks[name]
                    if entry[2] is None or entry[2]() is not None
                ]
                if alive:
                    self._eviction_hooks[name] = alive
                else:
                    self._eviction_hooks.pop(name, None)
        return evicted

    def evict_all(self) -> list[str]:
        """Evict all registered resident GPU workers."""
        return self.evict_other_engines(keep_family=None)

    def available_gb(self) -> float:
        value = self.budget_gb
        gpu = query_cuda_visible_nvidia_gpu()
        if gpu is not None:
            value = min(self.budget_gb, float(gpu["free_gb"]))
        elif os.environ.get("CUDA_VISIBLE_DEVICES") != "":
            probed_dxgi = False
            if is_windows() and find_nvidia_smi() is None:
                try:
                    from bdf_studio.core.gpu_detection import detect_windows_non_nvidia_gpu

                    non_nv = detect_windows_non_nvidia_gpu()
                    if non_nv is not None and non_nv.get("free_gb") is not None:
                        value = min(self.budget_gb, float(non_nv["free_gb"]))
                        probed_dxgi = True
                except Exception:
                    pass
            if not probed_dxgi:
                try:
                    import sys as _sys

                    from bdf_studio.core.engine_env import is_isolated_engine_python

                    torch_mod = _sys.modules.get("torch")
                    if torch_mod is None and not is_isolated_engine_python():
                        import torch as torch_mod  # type: ignore

                    if torch_mod is not None and torch_mod.cuda.is_available():
                        free, total = torch_mod.cuda.mem_get_info()
                        value = min(self.budget_gb, free / 1024**3)
                except Exception:
                    pass
        with self._lock:
            self._cached_available_gb = value
            self._cached_available_at = time.monotonic()
        return value

    def cached_available_gb(self, max_age_seconds: float = 5.0) -> float:
        now = time.monotonic()
        with self._lock:
            if self._cached_available_gb is not None and (now - self._cached_available_at) <= max(0.0, float(max_age_seconds)):
                return self._cached_available_gb
        return self.available_gb()

    def bounded_cached_available_gb(self, max_wait_seconds: float, max_age_seconds: float = 5.0) -> float:
        """Return cached free VRAM, waiting at most ``max_wait_seconds`` for a probe.

        Latency-sensitive callers (/api/health during cold start, polled by the
        desktop splash with a 2 s read timeout) must never block on a slow
        ``nvidia-smi`` subprocess. A single background probe is shared by all
        concurrent callers; when it does not land in time the configured budget is
        reported and the cache is filled as soon as the probe finishes.
        """
        now = time.monotonic()
        with self._lock:
            if self._cached_available_gb is not None and (now - self._cached_available_at) <= max(0.0, float(max_age_seconds)):
                return self._cached_available_gb
            budget = self.budget_gb
            event = self._probe_event
            start_probe = event is None
            if start_probe:
                event = threading.Event()
                self._probe_event = event
        assert event is not None
        if start_probe:
            def _run_probe() -> None:
                try:
                    probed = self.available_gb()
                    if probed is not None:
                        with self._lock:
                            self._cached_available_gb = float(probed)
                            self._cached_available_at = time.monotonic()
                except Exception:
                    pass
                finally:
                    with self._lock:
                        if self._probe_event is event:
                            self._probe_event = None
                    event.set()

            threading.Thread(target=_run_probe, name="bdf-studio-vram-probe", daemon=True).start()
        event.wait(max(0.0, float(max_wait_seconds)))
        with self._lock:
            return self._cached_available_gb if self._cached_available_gb is not None else budget

    @contextmanager
    def acquire(
        self,
        engine: str,
        estimated_gb: float,
        *,
        already_resident_gb: float = 0.0,
        preferred_gb: float | None = None,
        cancel_check: Callable[[], bool] | None = None,
        owner_id: str | None = None,
        timeout_s: float | None = None,
    ) -> Iterator[VRAMReservation]:
        """Reserve the GPU stage locally and across cooperating BDF Studio processes.

        The lock is intentionally held for the whole engine subprocess lifetime. Waiting is
        safer than failing a queued render: two heavy model families must never become
        co-resident on a 12GB card.
        """
        est = float(estimated_gb)
        if not math.isfinite(est) or est < 0.0:
            raise ValueError("estimated_gb must be a finite non-negative number")
        if est > self.budget_gb:
            raise RuntimeError(
                f"{engine} requires {est:.1f}GB, above configured {self.budget_gb:.1f}GB budget"
            )
        if timeout_s is not None:
            raw_timeout = float(timeout_s)
            if not math.isfinite(raw_timeout) or raw_timeout < 0.0:
                raise ValueError("timeout_s must be a finite non-negative number")
            deadline: float | None = time.monotonic() + raw_timeout
        else:
            deadline = None
        if cancel_check is not None and cancel_check():
            raise JobCancelled(f"VRAM reservation cancelled for {engine}")
        raw_resident = float(already_resident_gb or 0.0)
        if not math.isfinite(raw_resident) or raw_resident < 0.0:
            raise ValueError("already_resident_gb must be a finite non-negative number")
        resident = max(0.0, raw_resident)
        effective_need_gb = max(0.0, est - resident)
        if preferred_gb is not None:
            raw_preferred = float(preferred_gb)
            if not math.isfinite(raw_preferred) or raw_preferred < 0.0:
                raise ValueError("preferred_gb must be a finite non-negative number")
            capped_preferred = min(raw_preferred, self.budget_gb)
        else:
            capped_preferred = est
        effective_preferred_gb = max(effective_need_gb, max(0.0, capped_preferred - resident))
        while True:
            if cancel_check is not None and cancel_check():
                raise JobCancelled(f"VRAM reservation cancelled for {engine}")
            with self._lock:
                if self._active is None:
                    reservation = VRAMReservation(engine=engine, estimated_gb=est, device="cuda", acquired_at=time.time())
                    self._active = reservation
                    break
                active_name = self._active.engine
            if deadline is not None and time.monotonic() >= deadline:
                raise VRAMBusyError(
                    f"GPU VRAM is currently busy with '{active_name}'; retry after the active render completes"
                )
            time.sleep(0.05)

        handle = None
        try:
            if cancel_check is not None and cancel_check():
                raise JobCancelled(f"VRAM reservation cancelled for {engine}")
            lock_path = _vram_lock_path()
            self.evict_other_engines(keep_family=engine, keep_owner=owner_id)
            # Resolve the availability backend before entering the cross-process lock:
            # importing torch for the first time can take seconds, and doing that while
            # holding the lock needlessly serializes unrelated cooperating processes.
            self.available_gb()
            handle = _open_vram_lock(lock_path)
            remaining_timeout = max(0.0, deadline - time.monotonic()) if deadline is not None else None
            _acquire_file_lock(handle, cancel_check=cancel_check, timeout_s=remaining_timeout)
            avail = self.available_gb()
            auto_release = str(env_get("BDF_STUDIO_AUTO_RELEASE_FLASH_VRAM", "1") or "1").strip().lower() not in {
                "0", "false", "no", "off",
            }
            need_exceeds = effective_need_gb > avail + 0.25
            preferred_exceeds = auto_release and effective_preferred_gb > avail + 0.25
            if need_exceeds or preferred_exceeds:
                with self._lock:
                    providers = list(self._external_vram_hints.items())
                    release_hooks = dict(self._external_vram_release_hooks)
                if auto_release and release_hooks:
                    released_any = False
                    for hint_name, provider in providers:
                        hook = release_hooks.get(hint_name)
                        if hook is None:
                            continue
                        try:
                            used_gb, _desc = provider()
                        except Exception:
                            continue
                        if float(used_gb or 0.0) <= 0.0:
                            continue
                        try:
                            hook()
                            released_any = True
                        except Exception as exc:
                            logger.warning("External VRAM release hook for %s failed: %s", hint_name, exc)
                    if released_any:
                        target_gb = max(effective_need_gb, effective_preferred_gb)
                        deadline = time.monotonic() + 5.0
                        avail = self.available_gb()
                        while target_gb > avail + 0.25 and time.monotonic() < deadline:
                            if cancel_check is not None and cancel_check():
                                raise JobCancelled(f"VRAM reservation cancelled for {engine}")
                            time.sleep(0.25)
                            avail = self.available_gb()
                if effective_need_gb > avail + 0.25:
                    hint_notes: list[str] = []
                    for _hint_name, provider in providers:
                        try:
                            used_gb, desc = provider()
                        except Exception:
                            continue
                        if float(used_gb or 0.0) > 0.0 and str(desc or "").strip():
                            hint_notes.append(f"{str(desc).strip()} (~{float(used_gb):.1f}GB)")
                    suffix = (
                        f" (detected external VRAM consumer: {', '.join(hint_notes)}; stop it or free VRAM and retry)"
                        if hint_notes
                        else ""
                    )
                    raise RuntimeError(
                        f"insufficient free VRAM for {engine}: need {effective_need_gb:.1f}GB, "
                        f"available {avail:.1f}GB{suffix}"
                    )
            yield reservation
        finally:
            if handle is not None:
                try:
                    _release_file_lock(handle)
                finally:
                    try:
                        handle.close()
                    except Exception:
                        pass
            with self._lock:
                self._last_engine = self._active.engine if self._active else engine
                self._active = None
            self._empty_cache()

    def _empty_cache(self) -> None:
        try:
            import sys as _sys

            # Engine models run in subprocesses, so cache cleanup is only meaningful if
            # this orchestrator itself already imported and initialized CUDA.
            torch_mod = _sys.modules.get("torch")
            if torch_mod is not None and torch_mod.cuda.is_available() and torch_mod.cuda.is_initialized():
                torch_mod.cuda.empty_cache()
                torch_mod.cuda.ipc_collect()
        except Exception:
            pass

    def status(
        self,
        *,
        allow_cached: bool = False,
        cache_ttl_seconds: float = 5.0,
        probe_timeout_seconds: float | None = None,
    ) -> dict[str, object]:
        with self._lock:
            hooks = sorted(self._eviction_hooks.keys())
            active_engine = self._active.engine if self._active is not None else None
            last_engine = self._last_engine
        if probe_timeout_seconds is not None:
            avail = self.bounded_cached_available_gb(probe_timeout_seconds, cache_ttl_seconds)
        elif allow_cached:
            avail = self.cached_available_gb(cache_ttl_seconds)
        else:
            avail = self.available_gb()
        return {
            "budget_gb": self.budget_gb,
            "available_gb": avail,
            "active": active_engine,
            "last_engine": last_engine,
            "resident_hooks": hooks,
        }


vram_manager = VRAMManager()
