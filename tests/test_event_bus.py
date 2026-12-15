import asyncio
import threading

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
