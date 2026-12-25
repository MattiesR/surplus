"""Per-slot *user* usage of one bucket, from readings and logged tokens (baseline input, §6.1) — pure.

"User" = everything that is not a Surplus agent: manual Claude Code use (logged) plus usage Surplus cannot see
(claude.ai, the desktop app, other machines). Both compete with agents for the same limit (ADR 0011).

For every pair of consecutive readings in the same window (same reported reset, at most `max_gap` apart, not
going down), the interval `(a, b]` is *covered*:
- each manual event adds its estimated percent (cost model) to the slot it falls in;
- the rise the logs do not explain (`rise - manual - agent`, if positive) is invisible user usage, spread over
  the interval's slots in proportion to their overlap.
Without a cost model nothing can be explained, so the whole rise counts as user usage (agent spend included):
over-estimating the user is the safe direction.

**The reading is the truth; the cost model only divides it (ADR 0025).** The user's share of an interval never
exceeds its rise: when the estimates add up to more than the rise, they are scaled down to it. When agents
ran in the interval, an unexplained rest is split between user and agents in proportion to their estimates
(an agent under-estimated by the cost model is far likelier than the user on claude.ai at that moment; the
live jump detector still stops agents in that case). Without these two rules a week of agent runs could
read as more than 100% used by the user, and the next week's forecast left agents nothing.

A completed slot is *observed* when at least half of it is covered; it is then reported, with 0 if nothing
happened. Uncovered slots are left out: "not observed" is different from "no usage" (ADR 0010).

`estimated_slot_observations` fills the slots without readings (before Surplus ran, or while it was down)
from the Claude Code logs alone, so the forecast starts with weeks of history instead of a cold start
(ADR 0022). Such a slot is marked `estimated`: it cannot contain claude.ai or phone use.
"""

from __future__ import annotations

import bisect
import itertools
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta

from surplus.clock import ensure_utc
from surplus.domain.models import FIVE_HOUR, SEVEN_DAY, LimitReading
from surplus.predictor.baseline import SLOT, SlotObservation, slot_floor

MAX_GAP = timedelta(hours=6)
RESET_TOLERANCE = timedelta(minutes=5)
MIN_COVERAGE = 0.5
FLOAT_NOISE = 1e-6  # stream readings are fractions x 100: 28.999999999999996 is 29


@dataclass(frozen=True)
class CostedEvent:
    ts: datetime
    pct: float | None  # estimated % of the bucket (cost model); None when there is no coefficient
    is_agent: bool


def _pairs(
    bucket: str, readings: Iterable[LimitReading], max_gap: timedelta
) -> list[tuple[LimitReading, LimitReading]]:
    by_ts: dict[datetime, LimitReading] = {}
    for r in readings:
        if r.bucket != bucket or r.resets_at is None:
            continue  # manual readings carry no reset: a reset could hide between them
        ts = ensure_utc(r.ts)
        if ts not in by_ts or r.used_pct > by_ts[ts].used_pct:
            by_ts[ts] = r
    ordered = [by_ts[t] for t in sorted(by_ts)]
    out = []
    for a, b in itertools.pairwise(ordered):
        ra, rb = a.resets_at, b.resets_at
        if (
            ra is not None
            and rb is not None
            and abs(ensure_utc(ra) - ensure_utc(rb)) <= RESET_TOLERANCE
            and ensure_utc(b.ts) - ensure_utc(a.ts) <= max_gap
            and b.used_pct >= a.used_pct - FLOAT_NOISE
        ):
            out.append((a, b))
    return out


def _steps(
    bucket: str, readings: Iterable[LimitReading], max_gap: timedelta
) -> list[tuple[LimitReading, LimitReading]]:
    """Consecutive pairs merged until the bucket moved by a whole point (ADR 0025). Readings are integers and
    stream readings come seconds apart, so a single pair often rises 0 while its events did cost something;
    dividing per raw pair would drop them and hand the next step to whoever used Claude then."""
    out: list[tuple[LimitReading, LimitReading]] = []
    start: LimitReading | None = None
    prev: LimitReading | None = None
    for a, b in _pairs(bucket, readings, max_gap):
        if start is None or prev is not a:
            if start is not None and prev is not None:
                out.append((start, prev))
            start = a
        prev = b
        if b.used_pct - start.used_pct >= 1.0 - FLOAT_NOISE:
            out.append((start, b))
            start = None
    if start is not None and prev is not None:
        out.append((start, prev))
    return out


def _overlaps(start: datetime, end: datetime) -> list[tuple[datetime, float]]:
    """(slot_start, seconds of `(start, end]` inside that slot)."""
    out = []
    cur = slot_floor(start)
    while cur < end:
        lo, hi = max(cur, start), min(cur + SLOT, end)
        if hi > lo:
            out.append((cur, (hi - lo).total_seconds()))
        cur += SLOT
    return out


def user_slot_observations(
    bucket: str,
    readings: Iterable[LimitReading],
    events: Iterable[CostedEvent],
    now: datetime,
    max_gap: timedelta = MAX_GAP,
) -> list[SlotObservation]:
    now = ensure_utc(now)
    evs = sorted(events, key=lambda e: e.ts)
    usage: dict[datetime, float] = {}
    covered: dict[datetime, float] = {}
    i = 0
    for a, b in _steps(bucket, readings, max_gap):
        start, end = ensure_utc(a.ts), ensure_utc(b.ts)
        while i < len(evs) and ensure_utc(evs[i].ts) <= start:
            i += 1
        inside = []
        j = i
        while j < len(evs) and ensure_utc(evs[j].ts) <= end:
            inside.append(evs[j])
            j += 1
        rise = max(0.0, b.used_pct - a.used_pct)
        overlaps = _overlaps(start, end)
        span = (end - start).total_seconds()
        known = all(e.pct is not None for e in inside)
        if known:
            explained = sum(e.pct or 0.0 for e in inside)
            manual = sum(e.pct or 0.0 for e in inside if not e.is_agent)
            scale = min(1.0, rise / explained) if explained > 0 else 1.0  # never more than the rise
            for e in inside:
                if not e.is_agent:
                    s = slot_floor(e.ts)
                    usage[s] = usage.get(s, 0.0) + (e.pct or 0.0) * scale
            rest = max(0.0, rise - explained)
            agents_ran = any(e.is_agent for e in inside)
            invisible = rest * (manual / explained) if agents_ran and explained > 0 else rest
        else:
            invisible = rise  # nothing can be explained away: all of it may be the user
        for s, secs in overlaps:
            covered[s] = covered.get(s, 0.0) + secs
            usage[s] = usage.get(s, 0.0) + invisible * secs / span
    out = []
    for s in sorted(covered):
        if s + SLOT <= now and covered[s] >= MIN_COVERAGE * SLOT.total_seconds():
            out.append(SlotObservation(s, max(0.0, usage.get(s, 0.0))))
    return out


def estimated_slot_observations(
    events: Iterable[CostedEvent],
    measured: Iterable[datetime],
    start: datetime,
    now: datetime,
) -> list[SlotObservation]:
    """Every completed slot from `start` to `now` that `measured` does not cover, with the estimated percent
    of the manual events in it (0 if none). Empty when any manual event has no estimate: guessing 0 for it
    would under-estimate the user."""
    now = ensure_utc(now)
    manual = [e for e in events if not e.is_agent]
    if any(e.pct is None for e in manual):
        return []
    usage: dict[datetime, float] = {}
    for e in manual:
        s = slot_floor(ensure_utc(e.ts))
        usage[s] = usage.get(s, 0.0) + (e.pct or 0.0)
    skip = {slot_floor(ensure_utc(m)) for m in measured}
    out = []
    cur = slot_floor(ensure_utc(start))
    while cur + SLOT <= now:
        if cur not in skip:
            out.append(SlotObservation(cur, max(0.0, usage.get(cur, 0.0)), estimated=True))
        cur += SLOT
    return out


PAIR_MATCH = timedelta(minutes=20)  # a weekly reading this close before a 5-hour reading belongs to it


def paired_rises(
    five: Iterable[LimitReading],
    weekly: Iterable[LimitReading],
    max_gap: timedelta = timedelta(hours=1),
) -> list[tuple[float, float]]:
    """(5-hour rise, weekly rise) for each pair of consecutive 5-hour readings in one window that has a
    weekly reading (same week) at both ends: what one point of the 5-hour window really cost of the week
    (ADR 0025). Every reading source counts (probe, stream), so agents and the user are both in it."""
    wk = sorted(
        (r for r in weekly if r.bucket == SEVEN_DAY and r.resets_at is not None),
        key=lambda r: ensure_utc(r.ts),
    )
    times = [ensure_utc(r.ts) for r in wk]

    def weekly_at(ts: datetime) -> LimitReading | None:
        i = bisect.bisect_right(times, ts) - 1
        return wk[i] if i >= 0 and ts - times[i] <= PAIR_MATCH else None

    out = []
    for a, b in _pairs(FIVE_HOUR, five, max_gap):
        wa, wb = weekly_at(ensure_utc(a.ts)), weekly_at(ensure_utc(b.ts))
        if wa is None or wb is None or wa.resets_at is None or wb.resets_at is None:
            continue
        if abs(ensure_utc(wa.resets_at) - ensure_utc(wb.resets_at)) > RESET_TOLERANCE:
            continue  # the week reset in between
        rise_w = wb.used_pct - wa.used_pct
        if rise_w >= 0:
            out.append((b.used_pct - a.used_pct, rise_w))
    return out
