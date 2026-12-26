"""In-process event bus (plan §3). Subscribers get their own bounded queue; slow ones drop old events.
Anyone may publish from any thread: an asyncio queue filled from another thread does not wake its loop, so the
subscriber's own loop does the filling."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

STOPPING = "server.stopping"  # ends the pages' live streams


@dataclass(frozen=True)
class Event:
    type: str
    data: dict[str, Any] = field(default_factory=dict)


class EventBus:
    def __init__(self, maxsize: int = 100) -> None:
        self._subs: dict[asyncio.Queue[Event], asyncio.AbstractEventLoop] = {}
        self._maxsize = maxsize

    def publish(self, event: Event) -> None:
        try:
            here = asyncio.get_running_loop()
        except RuntimeError:  # a worker thread
            here = None
        for q, loop in list(self._subs.items()):
            if loop is here:
                self._put(q, event)
            else:
                with contextlib.suppress(RuntimeError):  # that loop has just closed
                    loop.call_soon_threadsafe(self._put, q, event)

    @staticmethod
    def _put(q: asyncio.Queue[Event], event: Event) -> None:
        if q.full():
            q.get_nowait()
        q.put_nowait(event)

    @contextlib.asynccontextmanager
    async def subscribe(self) -> AsyncIterator[asyncio.Queue[Event]]:
        q: asyncio.Queue[Event] = asyncio.Queue(self._maxsize)
        self._subs[q] = asyncio.get_running_loop()
        try:
            yield q
        finally:
            self._subs.pop(q, None)
