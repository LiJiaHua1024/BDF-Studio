import asyncio
import threading

import pytest

from bdf_studio.server.events import EventBus


def test_worker_thread_publish_is_handed_to_subscriber_loop():
    async def scenario():
        bus = EventBus()
        queue = bus.subscribe()
        producer = threading.Thread(target=bus.publish, args=("project_updated", {"project_id": "p1"}))
        producer.start()
        producer.join()
        # Before the loop turns, a correct cross-thread publication is only a
        # scheduled loop callback. Direct asyncio.Queue mutation from the worker
        # would already have made the item visible here.
        assert queue.empty()
        event = await asyncio.wait_for(queue.get(), timeout=1.0)
        assert event["type"] == "project_updated"
        assert event["payload"] == {"project_id": "p1"}
        bus.unsubscribe(queue)

    asyncio.run(scenario())


def test_same_loop_publish_remains_synchronous_and_queuefull_unsubscribes():
    async def scenario():
        bus = EventBus()
        queue = bus.subscribe()
        bus.publish("render_job", {"id": "job"})
        assert queue.qsize() == 1
        for index in range(queue.maxsize):
            bus.publish("render_job", {"id": f"fill-{index}"})
        assert queue.full()
        bus.publish("render_job", {"id": "overflow"})
        bus.publish("render_job", {"id": "after-overflow"})
        assert queue.full()
        assert queue.get_nowait()["payload"] == {"id": "job"}
        bus.unsubscribe(queue)

    asyncio.run(scenario())


@pytest.mark.asyncio
async def test_events_stream_sends_keepalive_comments_without_losing_events(monkeypatch):
    from bdf_studio.server import app as server_app

    monkeypatch.setattr(server_app, "SSE_KEEPALIVE_SECONDS", 0.05)
    subscribers_before = len(server_app.event_bus._subscribers)
    response = await server_app.events()
    frames = response.body_iterator

    assert (await anext(frames)).startswith("event: hello")
    assert await asyncio.wait_for(anext(frames), 2) == ": keepalive\n\n"
    assert await asyncio.wait_for(anext(frames), 2) == ": keepalive\n\n"

    server_app.event_bus.publish("project", {"id": "p1"})
    frame = await asyncio.wait_for(anext(frames), 2)
    while frame == ": keepalive\n\n":
        frame = await asyncio.wait_for(anext(frames), 2)
    assert frame.startswith("event: project\n") and '"id": "p1"' in frame

    await frames.aclose()
    assert len(server_app.event_bus._subscribers) == subscribers_before
