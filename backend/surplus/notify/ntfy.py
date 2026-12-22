"""ntfy push notifications (plan §10.1, Phase 6; ADR 0032): run reports, questions and alerts, one way.

- **Opt-in.** `NTFY_URL` in `secrets.env` (`surplus ntfy url`) turns it on: the full topic URL, such as
  `https://ntfy.sh/<a long random topic>`, or a self-hosted server. It is read again before every push, so
  setting, changing or removing it needs no restart.
- **The URL is a secret.** On ntfy.sh anyone who knows the topic can read the pushes, and the URL may carry
  `user:password@` or `:token@` for a protected server. It is never logged, printed or returned by the API:
  httpx's request log is silenced and errors are logged by type and status only.
- **HTTPS only**, so the topic and the pushes do not cross the network in clear text.
- **One way.** ntfy's action buttons would call back into Surplus, which needs a reachable URL (plan §10.1),
  so pushes carry no buttons; their text says where to act (dashboard, Telegram, `surplus runs`).
- **Same messages as Telegram** (`messages.py`): run reports, each open question of a report, a project paused
  by the circuit breaker, failed runs, stale limit readings (and when they are back), and idle agents that
  wait for the user (at most once per 6 hours).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol
from urllib.parse import urlsplit

import httpx
import structlog

from surplus.clock import Clock
from surplus.collector.service import Collector
from surplus.domain.events import Event, EventBus
from surplus.inbox import Inbox
from surplus.notify import messages as msg
from surplus.notify import schedule, views
from surplus.projects.service import ProjectService
from surplus.runner.service import RunService
from surplus.runner.state import RunState

logging.getLogger("httpx").setLevel(logging.WARNING)  # its INFO lines print the URL, topic included

log = structlog.get_logger(__name__)

TIMER_SECONDS = 60.0
IDLE_EVERY = timedelta(hours=6)
MAX_MESSAGE_BYTES = 4000  # ntfy turns longer messages into attachments
MAX_TITLE = 200
_TOPIC = re.compile(r"^[-_A-Za-z0-9]{1,64}$")  # ntfy's own topic rule


class NtfyError(Exception):
    """A failed push. Its text never contains the URL."""


@dataclass(frozen=True)
class Target:
    base: str  # scheme://[userinfo@]host[:port][/prefix], where ntfy's JSON publish endpoint is
    topic: str


def parse_url(url: str) -> Target:
    """`https://ntfy.sh/topic` → (https://ntfy.sh, topic). Errors never repeat the URL."""
    try:
        parts = urlsplit(url.strip())
        host = parts.hostname
        _ = parts.port  # raises on a bad port
    except ValueError:
        raise ValueError("not a URL") from None
    if parts.scheme != "https":
        raise ValueError("use an https:// URL, so the topic and pushes are encrypted")
    if not host:
        raise ValueError("the URL has no host")
    if parts.query or parts.fragment:
        raise ValueError("the URL must end with the topic (no ?query or #fragment)")
    prefix, _, topic = parts.path.rstrip("/").rpartition("/")
    if not _TOPIC.match(topic):
        raise ValueError("the URL must end with a topic: letters, digits, - and _ (at most 64)")
    return Target(base=f"{parts.scheme}://{parts.netloc}{prefix}", topic=topic)


def clip_bytes(text: str, limit: int = MAX_MESSAGE_BYTES) -> str:
    data = text.encode()
    if len(data) <= limit:
        return text
    return data[: limit - len("…".encode())].decode(errors="ignore") + "…"


def payload(target: Target, push: msg.Push) -> dict[str, Any]:
    """ntfy's JSON publish body (POST to the server root): UTF-8 titles, unlike its header form."""
    body: dict[str, Any] = {
        "topic": target.topic,
        "title": push.title[:MAX_TITLE],
        "message": clip_bytes(push.message),
        "priority": min(5, max(1, push.priority)),
    }
    if push.tags:
        body["tags"] = list(push.tags)
    return body


class NtfyApi(Protocol):
    async def publish(self, push: msg.Push) -> None: ...

    async def aclose(self) -> None: ...


class HttpNtfyApi:
    def __init__(self, url: str, client: httpx.AsyncClient | None = None) -> None:
        self._target = parse_url(url)
        self._client = client or httpx.AsyncClient(timeout=httpx.Timeout(20, connect=10))

    async def aclose(self) -> None:
        await self._client.aclose()

    async def publish(self, push: msg.Push) -> None:
        try:
            resp = await self._client.post(f"{self._target.base}/", json=payload(self._target, push))
        except Exception as exc:  # any error text may carry the URL: keep only its type
            raise NtfyError(f"publish: {type(exc).__name__}") from None
        if not resp.is_success:
            raise NtfyError(f"publish: HTTP {resp.status_code}")


class NtfyNotifier:
    """Listens to the event bus and a once-a-minute timer; pushes while `NTFY_URL` is set."""

    channel = "ntfy"

    def __init__(
        self,
        clock: Clock,
        bus: EventBus,
        url: Callable[[], str | None],
        runs: RunService,
        inbox: Inbox,
        projects: ProjectService,
        collector: Collector,
        api_factory: Callable[[str], NtfyApi] = HttpNtfyApi,
    ) -> None:
        self.clock, self.bus, self.url = clock, bus, url
        self.runs, self.inbox, self.projects, self.collector = runs, inbox, projects, collector
        self.api_factory = api_factory
        self.last_ok: datetime | None = None
        self.last_error: str | None = None
        self._api: NtfyApi | None = None
        self._api_url: str | None = None
        self._bad_url: str | None = None
        self._lock = asyncio.Lock()
        self._last_idle: datetime | None = None
        self._stale_alerted = False

    # ------------------------------------------------------------------ loops

    async def run_forever(self) -> None:
        timer = asyncio.create_task(self._timer())
        try:
            async with self.bus.subscribe() as q:
                while True:
                    await self.on_event(await q.get())
        finally:
            timer.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await timer
            await self.close()

    async def _timer(self) -> None:
        while True:
            await asyncio.sleep(TIMER_SECONDS)
            await self.tick()

    async def close(self) -> None:
        async with self._lock:
            if self._api is not None:
                await self._api.aclose()
            self._api, self._api_url = None, None

    async def api(self) -> NtfyApi | None:
        """The client for the current `NTFY_URL`, or None while it is unset or invalid."""
        url = await asyncio.to_thread(self.url)
        async with self._lock:
            if url == self._api_url and self._api is not None:
                return self._api
            if self._api is not None:
                await self._api.aclose()
                self._api, self._api_url = None, None
            if not url:
                return None
            try:
                self._api = self.api_factory(url)
            except ValueError as exc:
                if url != self._bad_url:  # say it once per value, without the value
                    self._bad_url = url
                    log.warning(f"{self.channel}.bad_url", error=str(exc))
                return None
            self._api_url = url
            log.info(f"{self.channel}.enabled")
            return self._api

    async def _push(self, push: msg.Push, kind: str) -> bool:
        api = await self.api()
        if api is None:
            return False
        try:
            await api.publish(push)
        except NtfyError as exc:
            self.last_error = str(exc)
            log.warning(f"{self.channel}.push_failed", kind=kind, error=str(exc))
            return False
        self.last_ok, self.last_error = self.clock.now(), None
        log.info(f"{self.channel}.pushed", kind=kind)
        return True

    # ------------------------------------------------------------------ events

    async def on_event(self, event: Event) -> None:
        if event.type not in ("run.reported", "project.paused", "dispatcher.idle", "run.changed"):
            return
        if event.type == "run.changed" and event.data.get("state") != RunState.FAILED.value:
            return
        try:
            if not await asyncio.to_thread(self.url):
                return
            if event.type == "run.reported":
                await self._on_report(int(event.data["id"]))
            elif event.type == "project.paused":
                pid = str(event.data.get("project_id", ""))
                name = await asyncio.to_thread(views.project_name, self.projects, pid)
                reason = str(event.data.get("reason", "circuit breaker"))
                await self._push(msg.alert_push(msg.paused_text(name, reason)), "project.paused")
            elif event.type == "dispatcher.idle":
                await self._on_idle(event.data)
            else:
                row = await asyncio.to_thread(self.runs.get, int(event.data["id"]))
                name = await asyncio.to_thread(views.project_name, self.projects, row.project_id)
                task = " ".join(x for x in (row.task_id, row.task_title) if x)
                text = msg.failed_text(row.id, name, task, row.error)
                await self._push(msg.alert_push(text, tags=("x",), url=f"/runs/{row.id}"), "run.failed")
        except Exception:
            log.exception(f"{self.channel}.event_failed", event=event.type)

    async def _on_report(self, run_id: int) -> None:
        row = await asyncio.to_thread(self.runs.get, run_id)
        view, report = await asyncio.to_thread(views.run_view, self.projects, row)
        await self._push(msg.run_push(view), "run.reported")
        if not report or not report.questions:
            return
        pending = [q for q in await asyncio.to_thread(self.inbox.pending) if q.run_id == run_id]
        for q in pending:
            push = msg.question_push(
                view.project_name, run_id, q.question_id, q.text, q.options, q.recommended
            )
            await self._push(push, "question.pending")

    async def _on_idle(self, data: dict[str, Any]) -> None:
        if not data.get("user_can_unblock"):
            return
        now = self.clock.now()
        if self._last_idle is not None and now - self._last_idle < IDLE_EVERY:
            return
        self._last_idle = now
        text = msg.idle_text(
            float(data["allowed_now"]), int(data["review"]), int(data["proposed"]), int(data["answer"])
        )
        await self._push(msg.alert_push(text, priority=3, tags=("zzz",)), "dispatcher.idle")

    # ------------------------------------------------------------------ the clock

    async def tick(self) -> None:
        """Once a minute: stale limit readings, and when they are back."""
        try:
            if not await asyncio.to_thread(self.url):
                return
            latest = await asyncio.to_thread(self.collector.latest)
            newest = max((_aware(r.ts) for r in latest), default=None)
            stale = schedule.readings_stale(newest, self.clock.now())
            if stale and not self._stale_alerted:
                self._stale_alerted = True
                await self._push(msg.alert_push(msg.STALE_TEXT), "readings.stale")
            elif not stale and self._stale_alerted:
                self._stale_alerted = False
                push = msg.alert_push(msg.FRESH_TEXT, priority=2, tags=("white_check_mark",))
                await self._push(push, "readings.fresh")
        except Exception:
            log.exception(f"{self.channel}.tick_failed")

    async def send_test(self) -> bool:
        """A test push (CLI or API); True when the push service took it."""
        return await self._push(
            msg.Push("Surplus", f"Test push: {self.channel} works.", tags=("tada",)), "test"
        )


def _aware(when: datetime) -> datetime:
    """SQLite gives naive datetimes back; they are UTC."""
    return when if when.tzinfo else when.replace(tzinfo=UTC)
