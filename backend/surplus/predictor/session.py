"""A session in progress goes on (ADR 0046) — pure.

The per-slot P90 forecast (plan §6.1) says what the user does at this hour of the week, whether or not they
are working right now. When they start at an unusual time it stays near zero, and every forecast slot that
passes gives its room back to the agents, who then spend it next to a user who is still working. In the last
hours before the weekly reset only the small end-of-week reserve is left to pay for that.

So while the user is active, their pace of the last hour is assumed to go on for `SESSION_HORIZON`: no slot of
that stretch is forecast below it. It can only raise a forecast, never lower one.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Sequence
from dataclasses import replace
from datetime import datetime, timedelta

from surplus.clock import ensure_utc
from surplus.predictor.baseline import SLOT, SlotForecast, SlotObservation, slot_floor

PACE_WINDOW = timedelta(hours=1)  # the completed slots the pace is measured over
SESSION_HORIZON = timedelta(hours=3)  # how long the session may still last


def session_pace(observations: Iterable[SlotObservation], now: datetime) -> float:
    """The user's mean usage per 15-min slot over the slots of the last hour in which they used anything, in
    the observations' own unit; 0 without any. Idle slots do not count: a session that began ten minutes ago
    is as fast as one that has lasted an hour."""
    end = slot_floor(now)
    recent = [
        o.manual_pct
        for o in observations
        if end - PACE_WINDOW <= slot_floor(o.slot_start) < end and o.manual_pct > 0
    ]
    return sum(recent) / len(recent) if recent else 0.0


def with_session(
    forecast: Sequence[SlotForecast], now: datetime, pace: float, horizon: timedelta = SESSION_HORIZON
) -> Sequence[SlotForecast]:
    """`forecast` with every P90 from `now` until `now + horizon` raised to at least `pace` per slot."""
    if not math.isfinite(pace) or pace < 0:
        raise ValueError(f"the session pace must be a finite value >= 0, got {pace}")
    if pace == 0:
        return forecast
    first = slot_floor(now)
    last = first + horizon - SLOT
    return [
        replace(f, p90_pct=max(f.p90_pct, pace)) if first <= ensure_utc(f.slot_start) <= last else f
        for f in forecast
    ]
