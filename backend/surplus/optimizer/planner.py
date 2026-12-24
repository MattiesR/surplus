"""Window planner (plan §7.2) — pure.

Plans per subscription window, until the weekly reset:
1. Window boundaries come from the latest *reported* 5-hour reset, projected as `reset + k x 5 h`
   (`reset_watcher.project_reset`), never computed from scratch. Recomputing from the newest reading every
   tick is the re-sync: when Claude reports a reset that moved by more than 5 minutes, `anchor_drift` says by
   how much (to log and show), and the new plan already follows it.
2. Each window's capacity is what fits next to the user's P90 usage, the window reserve and the hard stop.
3. The weekly surplus is spread over the windows in proportion to capacity x a back-loading weight that grows
   towards the weekly reset (capacity unused at a reset is lost, and uncertainty shrinks as it approaches),
   filled greedily up to each window's capacity; what one window cannot take goes to the others.
4. Quiet hours and holiday mode (ADR 0043) close time to automatic runs: a window without open time gets
   nothing and a later window that is partly closed offers its open share of the room. Every window keeps what
   step 3 gave it, as far as that fits; what does not fit moves to the windows with room left. The
   user's own forecast and the 5-hour rules do not change. When most of the last 48 h are closed, the
   end-of-week sweep starts earlier (`sweep_length`, ADR 0047).
5. While the user is active, their pace of the last hour is assumed to go on for 3 h (`predictor.session`,
   ADR 0046): it is a floor under both forecasts, so an unexpected session keeps the room it is about to need.
6. `allowed_now` is the current window's allocation, in pp of the 5-hour window; 0 while it is closed now.

Property (tested with hypothesis): under P90 user usage no window exceeds 100 - reserve or the hard stop, and
the week never exceeds 100 - weekly reserve or the weekly hard stop.
"""

from __future__ import annotations

import bisect
import itertools
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta

from surplus.clock import ensure_utc
from surplus.collector.reset_watcher import SHIFT_TOLERANCE, project_reset
from surplus.domain.models import FIVE_HOUR
from surplus.optimizer.budget import (
    SWEEP,
    BudgetConfig,
    WeeklyBudget,
    weekly_budget,
    window_capacity,
)
from surplus.optimizer.quiet import BlockedSpan
from surplus.predictor.baseline import SlotForecast, slot_floor
from surplus.predictor.session import SESSION_HORIZON, with_session
from surplus.predictor.span import NEAR_TERM

FIVE_HOURS = timedelta(hours=5)
DEFAULT_BUDGET = BudgetConfig()


@dataclass(frozen=True)
class PlanInputs:
    now: datetime
    five_reset: datetime  # latest reported reset of the 5-hour bucket
    weekly_reset: datetime  # latest reported reset of the weekly bucket
    five_used: float  # pp5, newest reading
    weekly_used: float  # ppw, newest reading
    five_forecast: Sequence[SlotForecast]  # user usage per slot, pp5, from now until the weekly reset
    weekly_forecast: Sequence[SlotForecast]  # user usage per slot, ppw, from now until the weekly reset
    confidence: float
    user_active: bool
    weekly_per_five: float  # ppw per pp5
    config: BudgetConfig = DEFAULT_BUDGET
    weekly_trend: float = 1.0  # budget.usage_trend of this week so far
    # The user's need from `now + NEAR_TERM` until the weekly reset, from whole past weeks (predictor.span,
    # ADR 0022), in ppw; the near term keeps its per-slot P90s. None: not enough observed weeks, so the sum
    # of the per-slot P90s is used for the whole stretch (the cautious cold start).
    weekly_need: float | None = None
    # The user's pace in the session in progress (`predictor.session.session_pace`), pp5 per 15-min slot. Only
    # used while `user_active`; 0: unknown, the forecast stands alone.
    session_pace: float = 0.0
    # When automatic runs are blocked, ordered and not overlapping (`quiet.blocked_spans`): until the weekly
    # reset, from `now` or from `config.max_sweep` before the reset, whichever is earlier (`sweep_length`).
    blocked: Sequence[BlockedSpan] = ()


@dataclass(frozen=True)
class PlannedWindow:
    start: datetime
    end: datetime
    current: bool
    manual_p90: float  # pp5 predicted for the user in [start, end)
    capacity: float  # pp5 an agent could use here
    allocation: float  # pp5 planned for agents
    reason: str
    open_share: float = 1.0  # the part of [start, end) in which automatic runs may work (ADR 0043)


@dataclass(frozen=True)
class Plan:
    generated_at: datetime
    anchor: datetime  # the 5-hour reset the windows are projected from
    weekly_reset: datetime
    weekly: WeeklyBudget
    windows: tuple[PlannedWindow, ...]
    weekly_per_five: float
    sweep: timedelta = SWEEP  # how long before the weekly reset the end-of-week sweep starts (ADR 0047)
    blocked_now: str | None = None  # "quiet hours" or "holiday mode" while they block automatic runs

    @property
    def allowed_now(self) -> float:
        if self.blocked_now is not None:
            return 0.0  # the current window's allocation is for later in the window
        return self.windows[0].allocation if self.windows else 0.0

    @property
    def planned_weekly(self) -> float:
        return sum(w.allocation for w in self.windows) * self.weekly_per_five


class _Cumulative:
    """Prefix sums of P90 per slot, so a window's total is two bisections instead of a scan."""

    def __init__(self, forecast: Sequence[SlotForecast]) -> None:
        ordered = sorted(forecast, key=lambda f: f.slot_start)
        self.starts = [ensure_utc(f.slot_start) for f in ordered]
        self.prefix = [0.0, *itertools.accumulate(f.p90_pct for f in ordered)]

    def total(self, start: datetime, end: datetime) -> float:
        lo = bisect.bisect_left(self.starts, slot_floor(start))
        hi = bisect.bisect_left(self.starts, end)
        return self.prefix[hi] - self.prefix[lo] if hi > lo else 0.0


def window_bounds(
    now: datetime, five_reset: datetime, weekly_reset: datetime
) -> list[tuple[datetime, datetime]]:
    """The current 5-hour window (from now) and the projected ones that start before the weekly reset."""
    now, weekly_reset = ensure_utc(now), ensure_utc(weekly_reset)
    end = project_reset(ensure_utc(five_reset), FIVE_HOUR, now)
    out = [(now, min(end, weekly_reset))] if now < weekly_reset else []
    while end < weekly_reset:
        out.append((end, min(end + FIVE_HOURS, weekly_reset)))
        end += FIVE_HOURS
    return out


def _blocked_time(start: datetime, end: datetime, blocked: Sequence[BlockedSpan]) -> timedelta:
    return sum((max(timedelta(0), min(end, b.end) - max(start, b.start)) for b in blocked), timedelta(0))


def sweep_length(weekly_reset: datetime, blocked: Sequence[BlockedSpan], cfg: BudgetConfig) -> timedelta:
    """How long before the weekly reset the end-of-week sweep starts (ADR 0047): `cfg.sweep`, or earlier when
    closed time leaves less than `cfg.sweep_open` of it open: then at the moment from which that much is open,
    at most `cfg.max_sweep` before the reset. `blocked` must cover that whole stretch, also the part that is
    already past, or the length would change while the week runs out."""
    end = ensure_utc(weekly_reset)
    earliest = end - cfg.max_sweep
    need, at = cfg.sweep_open, end  # walk back from the reset, over the open stretches between closed ones
    for b in reversed(blocked):
        if b.start >= at:
            continue
        if b.end <= earliest or at - b.end >= need:
            break
        need -= max(timedelta(0), at - b.end)
        at = b.start
    return min(cfg.max_sweep, max(cfg.sweep, end - (at - need)))


def _why(start: datetime, end: datetime, blocked: Sequence[BlockedSpan]) -> str:
    return " and ".join(dict.fromkeys(b.why for b in blocked if b.start < end and b.end > start))


def _hours(d: timedelta) -> str:
    return f"{d / timedelta(hours=1):.1f}".removesuffix(".0")


def _distribute(capacity: list[float], weights: list[float], total: float) -> list[float]:
    """Water-filling: shares of `total` by weight, capped at capacity; the excess goes to the others."""
    alloc = [0.0] * len(capacity)
    open_ = {i for i, c in enumerate(capacity) if c > 0 and weights[i] > 0}
    left = total
    while left > 1e-9 and open_:
        wsum = sum(weights[i] for i in open_)
        spilled = 0.0
        for i in sorted(open_):
            want = left * weights[i] / wsum
            room = capacity[i] - alloc[i]
            take = min(want, room)
            alloc[i] += take
            spilled += want - take
        open_ = {i for i in open_ if capacity[i] - alloc[i] > 1e-9}
        left = spilled
    return alloc


def plan(inputs: PlanInputs) -> Plan:
    cfg = inputs.config
    now = ensure_utc(inputs.now)
    weekly_reset = project_reset(ensure_utc(inputs.weekly_reset), "seven_day", now)
    cfg = replace(cfg, sweep=sweep_length(weekly_reset, inputs.blocked, cfg))
    bounds = window_bounds(now, inputs.five_reset, weekly_reset)
    pace = inputs.session_pace if inputs.user_active else 0.0
    five_cum = _Cumulative(with_session(inputs.five_forecast, now, pace))
    weekly_cum = _Cumulative(with_session(inputs.weekly_forecast, now, pace * inputs.weekly_per_five))
    slot_sum = weekly_cum.total(now, weekly_reset)
    manual_future = slot_sum
    if inputs.weekly_need is not None:
        near = weekly_cum.total(now, min(now + NEAR_TERM, weekly_reset))
        manual_future = min(slot_sum, near + max(0.0, inputs.weekly_need))
    weekly = weekly_budget(
        inputs.weekly_used,
        manual_future,
        inputs.confidence,
        weekly_reset - now,
        cfg,
        inputs.weekly_trend,
    )
    if pace > 0:
        weekly = replace(
            weekly,
            reasons=(
                *weekly.reasons,
                f"you are working now: your pace of {pace:.1f} pp per 15 min is kept free for the next"
                f" {_hours(SESSION_HORIZON)} h",
            ),
        )
    manual = [five_cum.total(s, e) for s, e in bounds]
    capacity = [
        window_capacity(inputs.five_used if i == 0 else 0.0, m, inputs.user_active and i == 0, cfg)
        for i, m in enumerate(manual)
    ]
    blocked_now = next((b.why for b in inputs.blocked if b.start <= now < b.end), None)
    closed = [_blocked_time(s, e, inputs.blocked) for s, e in bounds]
    share = [1 - c / (e - s) for c, (s, e) in zip(closed, bounds, strict=True)]
    n = len(bounds)
    ramp = [1 + cfg.backload * (i / (n - 1) if n > 1 else 1.0) for i in range(n)]
    r = max(inputs.weekly_per_five, 1e-9)
    alloc = _distribute(capacity, [c * w for c, w in zip(capacity, ramp, strict=True)], weekly.surplus / r)
    if any(closed):
        # The current window keeps all its room while it is open: what is left is used now or not at all, and
        # its time to the reset is not discounted either.
        capacity = [c if i == 0 and blocked_now is None else c * share[i] for i, c in enumerate(capacity)]
        # Every window keeps what it would get without closed time, as far as that fits; only the rest moves.
        alloc = [min(a, c) for a, c in zip(alloc, capacity, strict=True)]
        spare = [c - a for a, c in zip(alloc, capacity, strict=True)]
        moved = _distribute(
            spare,
            [c * w for c, w in zip(spare, ramp, strict=True)],
            max(0.0, weekly.surplus / r - sum(alloc)),
        )
        alloc = [a + m for a, m in zip(alloc, moved, strict=True)]
    windows = []
    for i, (s, e) in enumerate(bounds):
        if share[i] <= 0:
            reason = f"{_why(s, e, inputs.blocked)}: no automatic runs in this window"
        elif i == 0 and inputs.user_active and cfg.active_window_reserve >= 100:
            reason = "you are active: no agent work in this window"
        elif capacity[i] <= 0:
            reason = f"predicted busy: {manual[i]:.1f} pp for you (P90) + reserve leave no room"
        elif alloc[i] <= 0:
            reason = "no weekly surplus left for this window"
        else:
            reason = f"{alloc[i]:.1f} of {capacity[i]:.1f} pp: weekly surplus, weighted towards the reset"
            if i == 0 and inputs.user_active:
                reason += " (you are active: agents share the window)"
        if 0 < share[i] < 1:
            reason += f"; {_why(s, e, inputs.blocked)} for {_hours(closed[i])} of its {_hours(e - s)} h"
        windows.append(PlannedWindow(s, e, i == 0, manual[i], capacity[i], alloc[i], reason, share[i]))
    if any(closed):
        left = weekly_reset - now
        weekly = replace(
            weekly,
            reasons=(
                *weekly.reasons,
                f"{_why(now, weekly_reset, inputs.blocked)}: automatic runs may work"
                f" {_hours(left - sum(closed, timedelta(0)))} of the {_hours(left)} h until the weekly reset",
            ),
        )
    if cfg.sweep > inputs.config.sweep and weekly_reset - now < cfg.sweep:
        usual = inputs.config.sweep
        why = _why(weekly_reset - usual, weekly_reset, inputs.blocked)
        weekly = replace(
            weekly,
            reasons=(
                *weekly.reasons,
                f"the end-of-week sweep started {_hours(cfg.sweep)} h before the reset instead of"
                f" {_hours(usual)} h: most of the last {_hours(usual)} h are closed ({why})",
            ),
        )
    lost = weekly.surplus - sum(alloc) * r
    if lost > 0.5:
        # The 5-hour windows left cannot take the week's room: say so, it is lost at the reset (ADR 0025).
        weekly = replace(
            weekly,
            reasons=(
                *weekly.reasons,
                f"the {n} five-hour windows left can take {sum(alloc) * r:.1f} of the"
                f" {weekly.surplus:.1f} pp: {lost:.1f} pp of the week will go unused",
            ),
        )
    return Plan(
        now,
        ensure_utc(inputs.five_reset),
        weekly_reset,
        weekly,
        tuple(windows),
        inputs.weekly_per_five,
        cfg.sweep,
        blocked_now,
    )


def anchor_drift(previous: Plan | None, reported_reset: datetime) -> timedelta | None:
    """How far a newly reported 5-hour reset moved from the previous plan's grid, if more than 5 minutes."""
    if previous is None:
        return None
    reported = ensure_utc(reported_reset)
    k = round((reported - previous.anchor) / FIVE_HOURS)  # nearest boundary of the previous grid
    delta = reported - (previous.anchor + k * FIVE_HOURS)
    return delta if abs(delta) > SHIFT_TOLERANCE else None
