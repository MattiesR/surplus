"""The event bus, also when a worker thread publishes (T-071)."""

from __future__ import annotations

import asyncio
import threading
import time

from surplus.domain.events import Event, EventBus


async def test_an_event_from_a_thread_arrives_at_once() -> None:
    bus = EventBus()

    def publish() -> None:
        time.sleep(0.1)  # the loop sleeps by now
        bus.publish(Event("project.changed", {"id": "demo"}))

    async with bus.subscribe() as q:
        threading.Thread(target=publish).start()
        began = time.monotonic()
        # Nothing else wakes the loop before the timeout, as on a quiet server.
        assert (await asyncio.wait_for(q.get(), 3)).data == {"id": "demo"}
        assert time.monotonic() - began < 1.5


async def test_a_slow_reader_loses_the_oldest_and_order_stays() -> None:
    bus = EventBus(maxsize=2)
    async with bus.subscribe() as q:
        for n in range(3):
            bus.publish(Event(str(n)))
        await asyncio.to_thread(bus.publish, Event("3"))
        await asyncio.sleep(0)
        assert [q.get_nowait().type for _ in range(q.qsize())] == ["2", "3"]
