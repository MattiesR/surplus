"""Keeps the user's calendar busy times current for the v2 forecast (ADR 0048).

Off until `CALENDAR_ICS_URL` is set. It has its own loop, so a slow calendar server never delays the
collector's tick, and with it the kill switch. The URL is read again every minute: setting, changing or
removing it needs no restart. Busy times live in memory only; after a restart they are simply read again.
"""

from __future__ import annotations

import asyncio
import hashlib
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, tzinfo

import structlog

from surplus.clock import Clock
from surplus.collector.sources.ics import CalendarError, fetch_ics, parse_busy
from surplus.predictor.busy import BusyTimes

log = structlog.get_logger(__name__)

CHECK_SECONDS = 60.0
REFRESH_EVERY = timedelta(hours=1)
RETRY_EVERY = timedelta(minutes=15)
STALE_AFTER = timedelta(hours=24)  # without a successful read for this long, v2 does without the calendar
PAST = timedelta(weeks=8, days=1)  # the history v2 is fitted on (FORECAST_HISTORY)
AHEAD = STALE_AFTER + timedelta(days=1)  # covers the forecast's next 5 h until the busy times are stale


@dataclass(frozen=True)
class FeedState:
    """Replaced as a whole, so other threads never see half of an update."""

    fingerprint: str | None = None  # of the URL in use; None = no calendar
    busy: BusyTimes | None = None
    read_at: datetime | None = None  # the last successful read
    tried_at: datetime | None = None
    error: str | None = None  # why the last try failed, in Surplus's own words


def fingerprint(url: str) -> str:
    """Tells one calendar from another without keeping its URL."""
    return hashlib.sha256(url.encode()).hexdigest()[:16]


class CalendarFeed:
    def __init__(
        self,
        clock: Clock,
        url: Callable[[], str | None],
        tz: tzinfo,
        fetch: Callable[[str], bytes] = fetch_ics,
    ) -> None:
        self.clock, self.url, self.tz, self.fetch = clock, url, tz, fetch
        self.state = FeedState()

    async def run_forever(self) -> None:
        while True:
            try:
                await asyncio.to_thread(self.tick)
            except Exception:
                log.exception("calendar.tick_failed")
            await asyncio.sleep(CHECK_SECONDS)

    def current(self) -> tuple[str, BusyTimes] | None:
        """The calendar's fingerprint and busy times; None without a calendar or once they are stale."""
        s = self.state
        if s.fingerprint is None or s.busy is None or s.read_at is None:
            return None
        return (s.fingerprint, s.busy) if self.clock.now() - s.read_at < STALE_AFTER else None

    def tick(self) -> None:
        """Read the calendar when it is due. Blocking, at most about half a minute."""
        url, now = self.url(), self.clock.now()
        if not url:
            if self.state.fingerprint is not None:
                log.info("calendar.off")
            self.state = FeedState()
            return
        key = fingerprint(url)
        if key != self.state.fingerprint:
            self.state = FeedState(fingerprint=key)  # another calendar: forget the old one at once
        elif self.state.tried_at is not None:
            wait = RETRY_EVERY if self.state.error else REFRESH_EVERY
            if timedelta(0) <= now - self.state.tried_at < wait:
                return
        try:
            busy = parse_busy(self.fetch(url), now - PAST, now + AHEAD, self.tz)
        except CalendarError as exc:
            log.warning("calendar.read_failed", error=str(exc))
            self.state = replace(self.state, tried_at=now, error=str(exc))
            return
        log.info("calendar.read", busy_spans=len(busy.spans), known_from=busy.start.isoformat())
        self.state = FeedState(key, busy, now, now, None)
