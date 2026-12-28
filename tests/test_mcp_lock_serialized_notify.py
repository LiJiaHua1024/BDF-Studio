"""Regression tests for MCP project mutation lock serialization around save and notify_web (HIGH-09 / D2-01)."""
from __future__ import annotations

import ast
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import bdf_studio.mcp_server as mcp_module
from bdf_studio.core.project_locks import _LOCK_REGISTRY
from bdf_studio.core.project_store import ProjectStore

REPO_ROOT = Path(__file__).resolve().parents[1]

# Functions that allocate a brand-new unique project_id (no concurrent existing-project race).
_NEW_PROJECT_CREATORS = frozenset({
    "create_project",
    "instantiate_project_template",
    "create_builtin_project_template",
    "import_audio_project",
    "import_midi_project",
    "import_musicxml_project",
    "import_ufdata_project",
    "import_svp_project",
})

_NOTIFY_HELPERS = frozenset({
    "notify_web",
    "save_and_notify",
    "_notify_project_id_locked",
    "_notify_web_async",
    "_notify_project_id_async",
})


def test_mcp_existing_project_mutations_keep_save_and_notify_inside_lock() -> None:
    mcp_src = (REPO_ROOT / "bdf_studio" / "mcp_server.py").read_text(encoding="utf-8")
    tree = ast.parse(mcp_src)

    unlocked_calls: list[tuple[str, int, str]] = []

    for node in tree.body:
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if node.name in _NEW_PROJECT_CREATORS or node.name in _NOTIFY_HELPERS:
            continue

        def _walk(cur: ast.AST, locked: bool = False, owner: str = node.name) -> None:
            if isinstance(cur, ast.With):
                acquires_proj_lock = any(
                    "project_mutation_lock" in ast.unparse(item.context_expr)
                    for item in cur.items
                )
                for stmt in cur.body:
                    _walk(stmt, locked or acquires_proj_lock, owner)
                return
            if isinstance(cur, ast.Call):
                fn_name = ast.unparse(cur.func)
                if fn_name in {"notify_web", "save_and_notify"} or fn_name.endswith(".save"):
                    if not locked:
                        unlocked_calls.append((owner, cur.lineno, ast.unparse(cur)))
            for child in ast.iter_child_nodes(cur):
                _walk(child, locked, owner)

        _walk(node, False)

    assert unlocked_calls == [], f"Found unlocked project save/notify calls in mcp_server.py: {unlocked_calls}"


def test_concurrent_mcp_add_track_serializes_notify_web_order_and_swallows_timeout(
    tmp_path: Path,
    monkeypatch,
) -> None:
    store = ProjectStore(tmp_path / "projects")
    monkeypatch.setattr(mcp_module, "_store", lambda: store)

    created = json.loads(mcp_module.create_project("Concurrency Guard"))
    project_id = created["id"]

    notified_track_counts: list[int] = []
    held_during_notify: list[bool] = []
    first_notify_entered = threading.Event()
    record_lock = threading.Lock()

    def _instrumented_notify(project) -> None:
        # Verify the per-project reentrant lock is still held while notify_web runs.
        matching_states = [
            st for key, st in _LOCK_REGISTRY.items()
            if project_id in key and st.depth > 0 and st.owner is not None
        ]
        with record_lock:
            held_during_notify.append(bool(matching_states))
            idx = len(notified_track_counts)
            if idx == 0:
                first_notify_entered.set()
        if idx == 0:
            # Simulate a slow loopback HTTP notification on the first writer;
            # the second writer must wait on the project lock rather than overtaking it.
            time.sleep(0.06)
        with record_lock:
            notified_track_counts.append(len(project.tracks))

    monkeypatch.setattr(mcp_module, "notify_web", _instrumented_notify)

    def _worker_first() -> None:
        mcp_module.add_track(project_id, "Track A")

    def _worker_second() -> None:
        first_notify_entered.wait(timeout=2.0)
        mcp_module.add_track(project_id, "Track B")

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(_worker_first)
        f2 = pool.submit(_worker_second)
        f1.result(timeout=5.0)
        f2.result(timeout=5.0)

    assert all(held_during_notify), held_during_notify
    assert notified_track_counts == [2, 3], notified_track_counts

    # Best-effort notify_web failure/timeout must never abort a persisted project write.
    def _boom_urlopen(*_args, **_kwargs):
        raise TimeoutError("simulated 0.25s loopback timeout")

    monkeypatch.undo()
    monkeypatch.setattr(mcp_module, "_store", lambda: store)
    monkeypatch.setattr("urllib.request.urlopen", _boom_urlopen)
    mcp_module.add_track(project_id, "Track After Timeout")
    assert len(store.get(project_id).tracks) == 4
