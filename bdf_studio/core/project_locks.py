"""Cross-thread and cross-process reentrant locking helpers for project files."""
from __future__ import annotations

import asyncio
import contextvars
import threading
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from typing import Any

from bdf_studio.core.platform_utils import exclusive_file_lock, safe_project_id
from bdf_studio.core.project_store import ProjectStore


class _ReentrantProjectLockState:
    def __init__(self) -> None:
        self.cond = threading.Condition()
        self.owner: tuple[str, Any] | None = None
        self.owner_loop_thread_id: int | None = None
        self.depth: int = 0
        self.file_cm: Any = None


_LOCK_REGISTRY_GUARD = threading.Lock()
_LOCK_REGISTRY: dict[str, _ReentrantProjectLockState] = {}
_ASYNC_LOCK_OWNER: contextvars.ContextVar[tuple[str, object] | None] = contextvars.ContextVar(
    "bdf_project_async_lock_owner",
    default=None,
)


def _lock_state_for(lock_key: str) -> _ReentrantProjectLockState:
    with _LOCK_REGISTRY_GUARD:
        state = _LOCK_REGISTRY.get(lock_key)
        if state is None:
            state = _ReentrantProjectLockState()
            _LOCK_REGISTRY[lock_key] = state
        return state


def _sync_owner_for(lock_key: str) -> tuple[str, Any]:
    async_owner = _ASYNC_LOCK_OWNER.get()
    if async_owner is not None and async_owner[0] == lock_key:
        return ("async", async_owner[1])
    return ("thread", threading.get_ident())


def _has_running_event_loop() -> bool:
    try:
        asyncio.get_running_loop()
        return True
    except RuntimeError:
        return False


def _release_lock_state(state: _ReentrantProjectLockState, owner: tuple[str, Any]) -> None:
    file_cm_to_close = None
    with state.cond:
        if state.owner != owner or state.depth <= 0:
            return
        if state.depth > 1:
            state.depth -= 1
            return
        file_cm_to_close = state.file_cm
        state.file_cm = None
    try:
        if file_cm_to_close is not None:
            file_cm_to_close.__exit__(None, None, None)
    finally:
        with state.cond:
            if state.owner == owner:
                state.depth = 0
                state.owner = None
                state.owner_loop_thread_id = None
                state.cond.notify_all()


@contextmanager
def _reentrant_file_lock(lock_key: str, lock_path: Path):
    """Hold a reentrant in-process mutex plus an outermost cross-process file lock."""
    state = _lock_state_for(lock_key)
    owner = _sync_owner_for(lock_key)
    current_tid = threading.get_ident()
    on_running_loop = _has_running_event_loop()
    with state.cond:
        while state.owner is not None and state.owner != owner:
            if (
                on_running_loop
                and state.owner[0] == "async"
                and state.owner_loop_thread_id == current_tid
            ):
                raise RuntimeError(
                    "Cannot synchronously acquire contended project_mutation_lock on the event-loop thread "
                    "while another async_project_mutation_lock holds it; use async_project_mutation_lock "
                    "or offload to asyncio.to_thread"
                )
            state.cond.wait()
        state.owner = owner
        prev_depth = state.depth
        state.depth += 1
    if prev_depth == 0:
        file_cm = exclusive_file_lock(lock_path)
        try:
            file_cm.__enter__()
        except BaseException:
            with state.cond:
                if state.owner == owner:
                    state.depth = 0
                    state.owner = None
                    state.owner_loop_thread_id = None
                    state.cond.notify_all()
            raise
        with state.cond:
            state.file_cm = file_cm
    try:
        yield
    finally:
        _release_lock_state(state, owner)


def _project_lock_identity(store: ProjectStore, project_id: str) -> tuple[str, Path]:
    root = Path(store.root).resolve()
    safe_id = safe_project_id(project_id)
    locks_dir = (root / ".locks").resolve()
    lock_path = (locks_dir / f"{safe_id}.lock").resolve()
    if not lock_path.is_relative_to(locks_dir):
        raise ValueError("Invalid project id")
    return f"project:{root}:{safe_id}", lock_path


@contextmanager
def project_mutation_lock(store: ProjectStore, project_id: str):
    """Serialize cross-thread and cross-process mutations on one project document."""
    lock_key, lock_path = _project_lock_identity(store, project_id)
    with _reentrant_file_lock(lock_key, lock_path):
        yield


@asynccontextmanager
async def async_project_mutation_lock(store: ProjectStore, project_id: str):
    """Cooperatively serialize an async FastAPI project transaction against RenderService/MCP/CLI."""
    lock_key, lock_path = _project_lock_identity(store, project_id)
    state = _lock_state_for(lock_key)
    existing_async = _ASYNC_LOCK_OWNER.get()
    reentrant_async = existing_async is not None and existing_async[0] == lock_key
    async_token = existing_async[1] if reentrant_async else object()
    owner = ("async", async_token)
    loop_tid = threading.get_ident()
    while True:
        with state.cond:
            if state.owner is None or state.owner == owner:
                state.owner = owner
                state.owner_loop_thread_id = loop_tid
                prev_depth = state.depth
                state.depth += 1
                break
        await asyncio.sleep(0.005)
    if prev_depth == 0:
        file_cm = exclusive_file_lock(lock_path)
        handshake_lock = threading.Lock()
        cancelled = False
        acquired = False

        def _enter_file_lock() -> None:
            nonlocal acquired
            file_cm.__enter__()
            with handshake_lock:
                should_release = cancelled
                if not should_release:
                    acquired = True
            if should_release:
                file_cm.__exit__(None, None, None)

        try:
            await asyncio.to_thread(_enter_file_lock)
        except BaseException:
            with handshake_lock:
                cancelled = True
                need_release = acquired
                acquired = False
            if need_release:
                file_cm.__exit__(None, None, None)
            with state.cond:
                if state.owner == owner:
                    state.depth = 0
                    state.owner = None
                    state.owner_loop_thread_id = None
                    state.cond.notify_all()
            raise
        with state.cond:
            state.file_cm = file_cm
    ctx_tok = _ASYNC_LOCK_OWNER.set((lock_key, async_token))
    try:
        yield
    finally:
        _ASYNC_LOCK_OWNER.reset(ctx_tok)
        _release_lock_state(state, owner)
