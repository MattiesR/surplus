"""Promotion path for the v2 contextual forecast in the near-term plan (plan §6.2, ADR 0029) — pure, no I/O.

v1 (the seasonal baseline) is the live model. The user may promote v2 **by hand** (owner decision T-015 r14
Q1), and only while v2 beats v1 on the backtest. The rule is checked twice: when the user promotes it, and
again on every plan computation. If v2 stops winning, its backtest is stale, or it has no complete forecast
right now, the plan uses v1 again and says why. The stored choice stays, so the plan switches back to v2 once
v2 qualifies again.

v2 only replaces the **near term** (`NEAR_TERM`, the next 5 hours) of a bucket's per-slot forecast. That is
the stretch whose per-slot P90 sets the agents' hard stops. The rest of the week keeps v1 and the whole-week
span (ADR 0022).

The gate (`evaluate`):
- a backtest exists, is at most `MAX_BACKTEST_AGE` old and not from the future;
- it covers the last `BACKTEST_WINDOW` (4 weeks), with at most `MAX_BACKTEST_AGE` missing at the recent end;
- it scored at least `MIN_POINTS` forecast slots (500);
- v2's mean pinball loss is finite and strictly lower than v1's.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Protocol

from surplus.clock import ensure_utc
from surplus.predictor.baseline import SlotBasis, SlotForecast, slot_floor
from surplus.predictor.span import NEAR_TERM

MIN_POINTS = 500
BACKTEST_WINDOW = timedelta(weeks=4)
MAX_BACKTEST_AGE = timedelta(hours=24)
HELD = "v2 is promoted but held back: "


class ForecastModel(StrEnum):
    V1 = "v1"  # seasonal quantile baseline (plan §6.1)
    V2 = "v2"  # contextual model (plan §6.2)


@dataclass(frozen=True)
class BacktestScore:
    """v1 against v2 on the same forecast slots, for one bucket. Losses are the mean pinball loss over P50 and
    P90 of the bucket's percent per slot (lower is better)."""

    bucket: str
    computed_at: datetime
    window_start: datetime  # first scored slot
    window_end: datetime  # end of the last scored slot
    points: int  # scored forecast slots
    v1_loss: float
    v2_loss: float


class ContextualForecaster(Protocol):
    """What the plan needs from a v2 model: its latest backtest against v1, and its per-slot forecast.
    Either may be None (no model, not fitted yet, or not enough history)."""

    def backtest(self, bucket: str) -> BacktestScore | None: ...

    def forecast(self, bucket: str, start: datetime, end: datetime) -> Sequence[SlotForecast] | None: ...


class NoContextualModel:
    """No v2 model is installed: no backtest and no forecast, so v1 stays live whatever the user chose."""

    def backtest(self, bucket: str) -> BacktestScore | None:
        return None

    def forecast(self, bucket: str, start: datetime, end: datetime) -> Sequence[SlotForecast] | None:
        return None


@dataclass(frozen=True)
class Verdict:
    """May v2 be live for this bucket now?"""

    eligible: bool
    reasons: tuple[str, ...]


def evaluate(score: BacktestScore | None, now: datetime) -> Verdict:
    """Plan §6.2: promote v2 only if it beats v1 on backtest pinball loss over the last 4 weeks."""
    if score is None:
        return Verdict(False, ("there is no v2 backtest yet",))
    now = ensure_utc(now)
    computed = ensure_utc(score.computed_at)
    start, end = ensure_utc(score.window_start), ensure_utc(score.window_end)
    problems: list[str] = []
    if computed > now:
        problems.append("the backtest is dated in the future")
    elif now - computed > MAX_BACKTEST_AGE:
        problems.append(f"the backtest is {_hours(now - computed)} old (at most {_hours(MAX_BACKTEST_AGE)})")
    if end < now - MAX_BACKTEST_AGE or start > now - BACKTEST_WINDOW + MAX_BACKTEST_AGE or end <= start:
        covered = max(timedelta(0), end - start)
        problems.append(f"the backtest covers {covered.days} days, not the last {BACKTEST_WINDOW.days}")
    if score.points < MIN_POINTS:
        problems.append(f"the backtest scored {score.points} forecast slots (at least {MIN_POINTS})")
    if not (math.isfinite(score.v1_loss) and math.isfinite(score.v2_loss)):
        problems.append("a backtest loss is not a number")
    elif score.v2_loss >= score.v1_loss:
        problems.append(f"v2 does not beat v1 (pinball loss {score.v2_loss:.3f} vs {score.v1_loss:.3f})")
    if problems:
        return Verdict(False, tuple(problems))
    return Verdict(
        True,
        (
            f"v2 beats v1 over {score.points} forecast slots "
            f"(pinball loss {score.v2_loss:.3f} vs {score.v1_loss:.3f})",
        ),
    )


@dataclass(frozen=True)
class NearTerm:
    """The forecast the plan uses for one bucket, and which model fills its near term."""

    bucket: str
    preferred: ForecastModel  # what the user chose
    live: ForecastModel  # what the plan uses for the next `NEAR_TERM`
    reasons: tuple[str, ...]
    forecast: tuple[SlotForecast, ...]


def near_term(
    bucket: str,
    v1: Sequence[SlotForecast],
    v2: Sequence[SlotForecast] | None,
    preferred: ForecastModel,
    verdict: Verdict,
    now: datetime,
    horizon: timedelta = NEAR_TERM,
) -> NearTerm:
    """v1's forecast with v2 spliced into the slots of the next `horizon`, when the user promoted v2, the
    gate allows it, and v2 forecast every one of those slots with sane values. Otherwise v1, unchanged."""
    v1 = tuple(v1)

    def keep_v1(*reasons: str) -> NearTerm:
        return NearTerm(bucket, preferred, ForecastModel.V1, reasons, v1)

    if preferred is ForecastModel.V1:
        return keep_v1("v1 is the live model; v2 is shown in the backtest only")
    if not verdict.eligible:
        return keep_v1(*(HELD + r for r in verdict.reasons))
    if v2 is None:
        return keep_v1(HELD + "it has no forecast right now")
    end = ensure_utc(now) + horizon
    near = {f.slot_start for f in v1 if f.slot_start < end}
    by_slot: dict[datetime, SlotForecast] = {}
    for f in v2:
        start = ensure_utc(f.slot_start)
        if start in near:
            if f.bucket != bucket or slot_floor(start) != start:
                return keep_v1(HELD + "its forecast is for another bucket or slot grid")
            if not _sane(f):
                return keep_v1(HELD + f"invalid forecast at {start.isoformat()}")
            by_slot[start] = f
    missing = len(near - by_slot.keys())
    if missing:
        return keep_v1(HELD + f"{missing} of the next {len(near)} slots have no v2 forecast")
    spliced = tuple(
        replace(by_slot[f.slot_start], slot_start=f.slot_start, basis=SlotBasis.CONTEXTUAL)
        if f.slot_start in by_slot
        else f
        for f in v1
    )
    return NearTerm(
        bucket,
        preferred,
        ForecastModel.V2,
        (f"v2 forecasts the next {_hours(horizon)}", *verdict.reasons),
        spliced,
    )


def _sane(f: SlotForecast) -> bool:
    return math.isfinite(f.p50_pct) and math.isfinite(f.p90_pct) and 0 <= f.p50_pct <= f.p90_pct <= 100


def _hours(d: timedelta) -> str:
    return f"{d.total_seconds() / 3600:.0f} h"
