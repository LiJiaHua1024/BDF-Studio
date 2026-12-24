from __future__ import annotations

import asyncio
import logging
import threading
import time
from typing import Any

logger = logging.getLogger(__name__)


class _SubscriberQueue(asyncio.Queue):
    """Bounded subscriber queue that wakes blocked consumers when closed/evicted."""

    def __init__(self, loop: asyncio.AbstractEventLoop, maxsize: int = 256) -> None:
        super().__init__(maxsize=maxsize)
        self._loop = loop
        self.closed = False
        self.overflowed = False
        self._pending_resync_event: dict[str, Any] | None = None
        self._closed_event = asyncio.Event()

    def close(self) -> None:
        self.closed = True
        try:
            running_loop = asyncio.get_running_loop()
        except RuntimeError:
            running_loop = None
        if running_loop is self._loop:
            self._closed_event.set()
            return
        try:
            self._loop.call_soon_threadsafe(self._closed_event.set)
        except RuntimeError:
            pass

    async def get(self) -> Any:
        if not self.empty():
            return self.get_nowait()
        if self._pending_resync_event is not None:
            event = self._pending_resync_event
            self._pending_resync_event = None
            return event
        if self.closed:
            raise asyncio.CancelledError("event subscriber closed")
        get_task = asyncio.create_task(super().get())
        closed_task = asyncio.create_task(self._closed_event.wait())
        try:
            done, pending = await asyncio.wait(
                {get_task, closed_task},
                return_when=asyncio.FIRST_COMPLETED,
            )
            for task in pending:
                task.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
            if get_task in done and not get_task.cancelled():
                return get_task.result()
            if not self.empty():
                return self.get_nowait()
            if self._pending_resync_event is not None:
                event = self._pending_resync_event
                self._pending_resync_event = None
                return event
            raise asyncio.CancelledError("event subscriber closed")
        except BaseException:
            for task in (get_task, closed_task):
                if not task.done():
                    task.cancel()
            raise


class EventBus:
    def __init__(self):
        self._subscribers: dict[asyncio.Queue, asyncio.AbstractEventLoop] = {}
        self._lock = threading.RLock()
        self.overflow_evictions: int = 0

    def subscribe(self) -> asyncio.Queue:
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue = _SubscriberQueue(loop, maxsize=256)
        with self._lock:
            self._subscribers[queue] = loop
        return queue

    def unsubscribe(self, queue: asyncio.Queue) -> None:
        with self._lock:
            self._subscribers.pop(queue, None)
        if isinstance(queue, _SubscriberQueue):
            queue.close()

    def publish(self, event_type: str, payload: dict[str, Any]) -> None:
        """Publish from either the event loop or a worker thread.

        Most mutating FastAPI endpoints run in a threadpool. asyncio.Queue is not
        thread-safe, so cross-thread producers must hand delivery back to each
        subscriber's owning loop instead of touching the queue directly.
        """
        event = {"type": event_type, "time": time.time(), "payload": payload}
        try:
            running_loop = asyncio.get_running_loop()
        except RuntimeError:
            running_loop = None
        with self._lock:
            subscribers = list(self._subscribers.items())
        for queue, loop in subscribers:
            def deliver(target: asyncio.Queue = queue) -> None:
                if isinstance(target, _SubscriberQueue) and target.closed:
                    self.unsubscribe(target)
                    return
                try:
                    target.put_nowait(event)
                except asyncio.QueueFull:
                    if isinstance(target, _SubscriberQueue):
                        target.overflowed = True
                        target._pending_resync_event = {
                            "type": "resync_required",
                            "time": time.time(),
                            "payload": {"reason": "queue_overflow", "dropped_event": event_type},
                        }
                    self.overflow_evictions += 1
                    logger.warning(
                        "Evicted slow SSE subscriber after queue overflow (total evictions=%d, event=%s)",
                        self.overflow_evictions,
                        event_type,
                    )
                    self.unsubscribe(target)

            if running_loop is loop:
                deliver()
                continue
            try:
                loop.call_soon_threadsafe(deliver)
            except RuntimeError:
                self.unsubscribe(queue)


event_bus = EventBus()
