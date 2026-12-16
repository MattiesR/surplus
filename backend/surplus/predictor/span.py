"""What the user used in the same stretch of past weeks (ADR 0022) — pure.

Summing a P90 per 15-min slot over a whole week over-estimates a bursty user many times over: every slot's
P90 is close to its busiest week, and no real week has all its busy moments at once (day one on this machine:
128% of the week predicted for the remaining six days, while no past week used more than 64%). The remaining
week's need is therefore taken from whole past weeks: the usage in `[now - k weeks, reset - k weeks)` for each
past week `k` that was observed, and the highest of those totals (a P90 once there are ten or more weeks).

The next `NEAR_TERM` stays with the per-slot P90s: over a short stretch whole past weeks are often all 0,
and a burst right now is exactly what the user must never be short of. Callers ask for the stretch after it.
"""

from __future__ import annotations

import bisect
import math
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from surplus.clock import ensure_utc
from surplus.predictor.baseline import SLOT, SlotObservation, slot_floor

MAX_WEEKS = 8
NEAR_TERM = timedelta(hours=5)  # per-slot P90s cover this much ahead; spans cover the rest
MIN_WEEKS = 2  # fewer observed past weeks: no span estimate (the per-slot sum stays in charge)
MIN_COVERAGE = 0.9  # a past stretch counts when this share of its slots was observed
QUANTILE_FROM = 10  # with fewer weeks, the maximum


@dataclass(frozen=True)
class UsageHistory:
    """Observed user usage per slot with prefix sums, for fast stretch totals."""

    slots: tuple[datetime, ...]  # sorted slot starts
    cum: tuple[float, ...]  # cum[i] = total of slots[:i]

    @classmethod
    def build(cls, observations: Iterable[SlotObservation]) -> UsageHistory:
        by_slot: dict[datetime, float] = defaultdict(float)
        for o in observations:
            by_slot[slot_floor(o.slot_start)] += o.manual_pct
        slots = tuple(sorted(by_slot))
        cum = [0.0]
        for s in slots:
            cum.append(cum[-1] + by_slot[s])
        return cls(slots, tuple(cum))

    def span(self, start: datetime, end: datetime) -> tuple[float, int]:
        """(usage, observed slots) of the slots starting in `[start, end)`."""
        lo = bisect.bisect_left(self.slots, slot_floor(ensure_utc(start)))
        hi = bisect.bisect_left(self.slots, ensure_utc(end))
        return self.cum[hi] - self.cum[lo], hi - lo

    def past_spans(
        self,
        start: datetime,
        end: datetime,
        max_weeks: int = MAX_WEEKS,
        min_coverage: float = MIN_COVERAGE,
    ) -> list[float]:
        """Usage in the same stretch `k` weeks ago, for every observed `k` in 1..max_weeks."""
        start, end = slot_floor(ensure_utc(start)), ensure_utc(end)
        needed = max(0, math.ceil((end - start) / SLOT))
        out = []
        for k in range(1, max_weeks + 1):
            shift = timedelta(weeks=k)
            total, observed = self.span(start - shift, end - shift)
            if needed == 0 or observed >= min_coverage * needed:
                out.append(total)
        return out


def span_need(
    values: Sequence[float], min_weeks: int = MIN_WEEKS, quantile: float | None = None
) -> float | None:
    """The user's need for the stretch: the highest past total (P90 from `QUANTILE_FROM` weeks on), or the
    given quantile of the past totals."""
    if len(values) < min_weeks:
        return None
    ordered = sorted(values)
    if quantile is not None:
        return ordered[max(0, math.ceil(quantile * len(ordered)) - 1)]
    if len(ordered) < QUANTILE_FROM:
        return ordered[-1]
    return ordered[math.ceil(0.9 * len(ordered)) - 1]
