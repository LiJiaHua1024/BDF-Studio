from __future__ import annotations

import asyncio
import threading
import time
from typing import Any


class EventBus:
    def __init__(self):
        self._subscribers: dict[asyncio.Queue, asyncio.AbstractEventLoop] = {}
        self._lock = threading.RLock()

    def subscribe(self) -> asyncio.Queue:
        queue: asyncio.Queue = asyncio.Queue(maxsize=256)
        loop = asyncio.get_running_loop()
        with self._lock:
            self._subscribers[queue] = loop
        return queue

    def unsubscribe(self, queue: asyncio.Queue) -> None:
        with self._lock:
            self._subscribers.pop(queue, None)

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
                try:
                    target.put_nowait(event)
                except asyncio.QueueFull:
                    self.unsubscribe(target)

            if running_loop is loop:
                deliver()
                continue
            try:
                loop.call_soon_threadsafe(deliver)
            except RuntimeError:
                self.unsubscribe(queue)


event_bus = EventBus()
