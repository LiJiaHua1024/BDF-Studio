"""Regression tests for project_locks event-loop self-deadlock protection (CORE-SVS-60)."""
from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from bdf_studio.core.project_locks import (
    _ASYNC_LOCK_OWNER,
    async_project_mutation_lock,
    project_mutation_lock,
)
from bdf_studio.core.project_store import ProjectStore


def test_sync_project_lock_rejects_same_loop_thread_contention(tmp_path: Path) -> None:
    store = ProjectStore(tmp_path / "projects")

    async def _run() -> None:
        acquired = asyncio.Event()
        release = asyncio.Event()

        async def _holder() -> None:
            async with async_project_mutation_lock(store, "proj_contended"):
                acquired.set()
                await release.wait()

        holder_task = asyncio.create_task(_holder())
        await acquired.wait()

        async def _contender_on_loop() -> None:
            _ASYNC_LOCK_OWNER.set(None)
            with pytest.raises(
                RuntimeError,
                match=r"async_project_mutation_lock.*asyncio\.to_thread",
            ):
                with project_mutation_lock(store, "proj_contended"):
                    pass

        await asyncio.create_task(_contender_on_loop())
        release.set()
        await holder_task

        # After the async holder releases, synchronous acquisition succeeds again.
        with project_mutation_lock(store, "proj_contended"):
            pass

    asyncio.run(_run())


def test_same_async_context_reentrancy_and_worker_thread_wait_preserved(tmp_path: Path) -> None:
    store = ProjectStore(tmp_path / "projects")

    async def _run() -> None:
        order: list[str] = []
        worker_entered = asyncio.Event()

        async with async_project_mutation_lock(store, "proj_reentrant"):
            order.append("async_outer")
            # Reentrant synchronous entry inside the same async context must succeed.
            with project_mutation_lock(store, "proj_reentrant"):
                order.append("sync_reentrant_on_loop")

            def _worker_thread_acquire() -> None:
                # Worker threads lack the caller's async token if cleared or spawned cleanly.
                _ASYNC_LOCK_OWNER.set(None)
                with project_mutation_lock(store, "proj_reentrant"):
                    order.append("worker_acquired")

            worker_future = asyncio.create_task(asyncio.to_thread(_worker_thread_acquire))
            await asyncio.sleep(0.03)
            assert "worker_acquired" not in order
            order.append("async_releasing")

        await worker_future
        worker_entered.set()
        assert order == [
            "async_outer",
            "sync_reentrant_on_loop",
            "async_releasing",
            "worker_acquired",
        ]

    asyncio.run(_run())
