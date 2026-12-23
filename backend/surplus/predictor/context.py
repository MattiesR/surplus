"""What the user tells the v2 forecast about their days (plan §6.2, ADR 0047) — pure.

- **Days off**: local dates the user entered by hand, past and coming. v2 learns from the past ones how the
  user's usage changes on a day off. This is not
  holiday mode (ADR 0030), which decides whether agents may run.
- **Busy times**: when the user's calendar says they are busy. Only the times; titles, places and people are
  never kept. v2 may only raise its P90 with them (`contextual.py`).
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from surplus.clock import ensure_utc
from surplus.predictor.baseline import SLOT, slot_floor

DAY = timedelta(days=1)
MAX_RANGE_DAYS = 92  # like a holiday (ADR 0030): a longer range is more likely a typo
MAX_DAYS_OFF = 1000


@dataclass(frozen=True, order=True)
class DayRange:
    first: date
    last: date  # included

    def __str__(self) -> str:
        return str(self.first) if self.first == self.last else f"{self.first} to {self.last}"


@dataclass(frozen=True, order=True)
class BusySpan:
    start: datetime  # UTC, inclusive
    end: datetime  # UTC, exclusive


@dataclass(frozen=True)
class Calendar:
    """The busy times of the last fetch: every busy moment in [start, end) that the calendar knew of."""

    fetched_at: datetime
    start: datetime
    end: datetime
    spans: tuple[BusySpan, ...]


@dataclass(frozen=True)
class ForecastContext:
    days_off: frozenset[date] = frozenset()  # local dates
    busy: frozenset[datetime] = frozenset()  # UTC starts of the 15-min slots with a calendar event


NO_CONTEXT = ForecastContext()


def days_in(first: date, last: date) -> frozenset[date]:
    """The days of a range, both ends included."""
    if last < first:
        raise ValueError("the last day must be on or after the first day")
    n = (last - first).days + 1
    if n > MAX_RANGE_DAYS:
        raise ValueError(f"one range has at most {MAX_RANGE_DAYS} days")
    return frozenset(first + i * DAY for i in range(n))


def without(days: Iterable[date], first: date, last: date) -> frozenset[date]:
    """`days` minus the range. Any length: neighbouring days are shown as one, possibly long, range."""
    if last < first:
        raise ValueError("the last day must be on or after the first day")
    return frozenset(d for d in days if not first <= d <= last)


def day_ranges(days: Iterable[date]) -> tuple[DayRange, ...]:
    """The days as ranges, in order; days that follow each other are one range."""
    out: list[DayRange] = []
    for d in sorted(set(days)):
        if out and d - out[-1].last == DAY:
            out[-1] = DayRange(out[-1].first, d)
        else:
            out.append(DayRange(d, d))
    return tuple(out)


def merge_spans(spans: Iterable[BusySpan], start: datetime, end: datetime) -> tuple[BusySpan, ...]:
    """The busy time inside [start, end), in order and without overlaps."""
    out: list[BusySpan] = []
    for s in sorted(spans):
        a, b = max(ensure_utc(s.start), ensure_utc(start)), min(ensure_utc(s.end), ensure_utc(end))
        if b <= a:
            continue
        if out and a <= out[-1].end:
            out[-1] = BusySpan(out[-1].start, max(out[-1].end, b))
        else:
            out.append(BusySpan(a, b))
    return tuple(out)


def busy_slots(spans: Iterable[BusySpan]) -> frozenset[datetime]:
    """Every slot that a busy time touches."""
    out: set[datetime] = set()
    for s in spans:
        t = slot_floor(s.start)
        while t < s.end:
            out.add(t)
            t += SLOT
    return frozenset(out)
