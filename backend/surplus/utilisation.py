"""How full each past week of the weekly limit got, for the Insights page (ADR 0047) — pure.

A week here is a window of the weekly limit, from one reset Claude reported to the next, not a calendar week:
the percentage starts at 0 again at the reset, so it has no meaning for any other span.
"""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from surplus.collector.reset_watcher import SHIFT_TOLERANCE, weekly_windows
from surplus.collector.split import Split

_WEEK = timedelta(days=7)
# A finished week whose last reading is older than this at its end may have ended fuller than was read:
# a whole 5-hour window could have been used unseen.
UNSEEN_END = timedelta(hours=5)


@dataclass(frozen=True)
class WeeklyReading:
    """A reading of the weekly limit that came with a reset time."""

    ts: datetime
    used_pct: float
    resets_at: datetime


@dataclass(frozen=True)
class WeekUse:
    start: datetime
    end: datetime  # the reset; earlier if Claude moved it
    current: bool
    used_pct: float  # the highest reading: usage only rises until the reset
    last_reading_at: datetime

    @property
    def may_be_higher(self) -> bool:
        """The week is over, but nobody looked near its end."""
        return not self.current and self.end - self.last_reading_at > UNSEEN_END


def recorded_since(now: datetime, count: int) -> datetime:
    """Readings from here on are enough for the last `count` weeks."""
    return now - _WEEK * (count + 1)


def week_use(readings: Iterable[WeeklyReading], now: datetime, count: int) -> list[WeekUse]:
    """The recorded weeks among the last `count`, oldest first. Weeks without a reading are not in it.

    `readings` in reading order. Only a reading whose own reset is the week's reset counts, so an idle status
    line that repeats last week's percentage cannot fill the new week.
    """
    readings = list(readings)
    windows = weekly_windows((r.ts, r.resets_at) for r in readings)
    starts = [start for start, _ in windows]
    seen: dict[int, tuple[float, datetime]] = {}
    for r in readings:
        start = r.resets_at - _WEEK
        i = bisect_right(starts, start + SHIFT_TOLERANCE) - 1
        if i < 0 or start - starts[i] > SHIFT_TOLERANCE or not r.ts < windows[i][1]:
            continue
        used, last = seen.get(i, (0.0, r.ts))
        seen[i] = max(used, r.used_pct), max(last, r.ts)
    oldest = now - _WEEK * (count - 1)
    weeks = [
        WeekUse(start, end, start <= now < end, *seen[i])
        for i, (start, end) in enumerate(windows)
        if i in seen and end > oldest
    ]
    return weeks[-count:]


def average_used(weeks: Sequence[WeekUse]) -> float | None:
    """Mean of the finished weeks; the current one is still filling up."""
    done = [w.used_pct for w in weeks if not w.current]
    return sum(done) / len(done) if done else None


def scaled_split(split: Split | None, used_pct: float) -> Split | None:
    """`split` with the same shares, adding up to `used_pct`; None when nobody's share was measured.

    The breakdown and the percentage are read and rounded separately, so they can differ a little.
    """
    if split is None or split.total <= 0:
        return None
    k = used_pct / split.total
    return Split(manual=split.manual * k, agent=split.agent * k, invisible=split.invisible * k)
