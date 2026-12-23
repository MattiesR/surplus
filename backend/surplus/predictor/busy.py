"""When the user's calendar is busy: an optional input of the v2 forecast (plan §6.2, ADR 0048). Pure.

Only times are kept, never titles or people: `collector/sources/ics.py` turns a calendar into `BusyTimes`.
"""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime

from surplus.clock import ensure_utc
from surplus.predictor.baseline import SLOT

Span = tuple[datetime, datetime]  # UTC, end exclusive
UNKNOWN = -1.0  # the feature of a slot the calendar says nothing about


@dataclass(frozen=True)
class BusyTimes:
    """Merged busy spans, in order, and the stretch the calendar is known for."""

    start: datetime  # UTC, inclusive
    end: datetime  # UTC, exclusive
    spans: tuple[Span, ...]

    @classmethod
    def build(cls, spans: Iterable[Span], start: datetime, end: datetime) -> BusyTimes:
        """The spans within [start, end), overlaps merged. Some calendars publish only the recent past, so
        the time before their first busy span counts as unknown, not as free."""
        start, end = ensure_utc(start), ensure_utc(end)
        merged: list[Span] = []
        for a, b in sorted((max(ensure_utc(a), start), min(ensure_utc(b), end)) for a, b in spans):
            if b <= a:
                continue
            if merged and a <= merged[-1][1]:
                merged[-1] = (merged[-1][0], max(merged[-1][1], b))
            else:
                merged.append((a, b))
        return cls(merged[0][0] if merged else start, end, tuple(merged))

    def share(self, slot_start: datetime) -> float:
        """How much of the 15-minute slot is busy (0-1), or UNKNOWN outside the known stretch."""
        a = ensure_utc(slot_start)
        b = a + SLOT
        if b <= self.start or a >= self.end:
            return UNKNOWN
        busy = 0.0
        i = max(0, bisect_right(self.spans, a, key=lambda s: s[0]) - 1)
        while i < len(self.spans) and self.spans[i][0] < b:
            overlap = min(self.spans[i][1], b) - max(self.spans[i][0], a)
            busy += max(0.0, overlap / SLOT)
            i += 1
        return busy
