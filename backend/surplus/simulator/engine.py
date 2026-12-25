"""The simulator (plan §13): a user profile through predictor, optimizer and guard rails, with a fake runner.

"This is the most important test in the project." Everything except the runner is the real code: the
seasonal baseline (refitted daily on what it observed), confidence, the activity signal, the window planner
and the hard stops. Time advances in 15-min steps:

1. resets: the 5-hour window on its grid, the week on Wednesday 20:00;
2. dispatcher: while runs are active, plan every step and stop them when `allowed_now` reaches 0 (a run's
   hard stop was set by an older plan, and it may outlive a 5-hour reset). When a run slot is free and the
   user is idle (or lets agents run while active, ADR 0024), start a run if `allowed_now` leaves every run,
   the new one included, room for a task. A run's hard stop is absolute, like the real runner's: the 5-hour
   usage at its start + `allowed_now`, so parallel runs share one budget and the user's own use counts
   against it;
3. guard rails: hard stops end runs at the caps. The kill switch only blocks new starts (ADR 0038, readings
   are always fresh here): runs already going continue while the user is active, planned with the normal
   window reserve. Quiet hours (ADR 0030) stop runs and block starts; the planner knows them (ADR 0043);
4. the agents spend (before the user, the conservative order), then the user's demand is served.

A **user-blocked incident** is a slot where the user's demand could not be served because a limit was at
100% *and agents had spent in that window (or week)*. Utilisation = how much of each week's limit got used.
The first `warmup_weeks` only build history (no agents) and are not reported.
"""

from __future__ import annotations

import bisect
import random
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta

from surplus.clock import FakeClock
from surplus.domain.models import FIVE_HOUR, SEVEN_DAY
from surplus.optimizer.budget import BudgetConfig, usage_trend, weekly_cap
from surplus.optimizer.guard_rails import PLAN_EMPTY_PCT
from surplus.optimizer.planner import PlanInputs, plan, sweep_length
from surplus.optimizer.quiet import BlockedSpan, blocked_spans
from surplus.predictor.baseline import SlotForecast, SlotObservation, fit_baseline
from surplus.predictor.confidence import ConfidenceInputs, confidence
from surplus.predictor.session import session_pace
from surplus.predictor.span import NEAR_TERM, UsageHistory, span_need
from surplus.predictor.template import parse_working_hours, template_for
from surplus.simulator.profiles import SLOT, Profile

# An arbitrary weekly reset for the simulation: a Wednesday, 20:00 UTC.
WEEKLY_RESET = datetime(2026, 1, 7, 20, 0, tzinfo=UTC)
EPS = 1e-9


@dataclass(frozen=True)
class SimConfig:
    weeks: int = 4
    warmup_weeks: int = 3
    seed: int = 1
    weekly_per_five: float = 0.1  # the simulated plan: a full 5-h window = 10% of the week
    five_offset: timedelta = timedelta(hours=2, minutes=30)  # first 5-h reset after the start
    run_rate: float = 4.0  # pp5 an agent spends per 15 min
    min_run_pct: float = 5.0  # a task needs room: do not start a run for less than this (pp5)
    max_run_slots: int = 8  # a run lasts at most 2 h
    budget: BudgetConfig = field(default_factory=BudgetConfig)
    working_hours: str | None = None  # the cold-start template (ADR 0015)
    span_need: bool = True  # the weekly need from whole past weeks (ADR 0022); False: per-slot P90 sum
    parallel: int = 1  # runs at once (ADR 0024)
    while_active: bool = False  # agents keep running while the user works (ADR 0024)
    need_quantile: float | None = None  # span_need's quantile (None: its default rule)
    quiet_hours: str | None = None  # no automatic runs then, UTC (ADR 0030)
    plan_quiet: bool = True  # the planner knows the quiet hours (ADR 0043); False: only the dispatcher does
    session_pace: bool = True  # an active user's pace is assumed to go on (ADR 0046); False: forecast only


@dataclass(frozen=True)
class Incident:
    ts: datetime
    bucket: str
    demand: float
    served: float


@dataclass(frozen=True)
class WeekStats:
    start: datetime
    user_pct: float  # ppw
    agent_pct: float  # ppw

    @property
    def total_pct(self) -> float:
        return self.user_pct + self.agent_pct


@dataclass
class SimResult:
    profile: str
    weeks: list[WeekStats] = field(default_factory=list)
    incidents: list[Incident] = field(default_factory=list)
    self_blocked: int = 0  # the user alone exhausted a limit: not Surplus's doing
    runs: int = 0
    runs_through_activity: int = 0  # runs that kept working while the user was active (ADR 0038)
    hard_stops: int = 0
    plan_stops: int = 0  # running agents stopped because the plan had no room left
    quiet_stops: int = 0  # running agents stopped because quiet hours began

    @property
    def utilisation(self) -> float:
        return sum(w.total_pct for w in self.weeks) / (100.0 * len(self.weeks)) if self.weeks else 0.0

    def summary(self) -> str:
        return (
            f"{self.profile}: utilisation {self.utilisation:.0%} over {len(self.weeks)} weeks "
            f"(user {sum(w.user_pct for w in self.weeks) / max(1, len(self.weeks)):.0f}% + agents "
            f"{sum(w.agent_pct for w in self.weeks) / max(1, len(self.weeks)):.0f}% a week), "
            f"{len(self.incidents)} user-blocked incidents, {self.runs} runs, "
            f"{self.runs_through_activity} kept going while you worked, "
            f"{self.plan_stops} stopped when the plan ran out, "
            f"{self.self_blocked} slots where you blocked yourself"
        )


@dataclass
class _Run:
    cap: float  # absolute pp5: the 5-hour usage at the start + allowed_now
    slots: int = 0
    shared: bool = False  # the user was active while it ran


def simulate(profile: Profile, cfg: SimConfig = SimConfig()) -> SimResult:
    r = cfg.weekly_per_five
    start = WEEKLY_RESET - timedelta(weeks=cfg.warmup_weeks)
    eval_start = WEEKLY_RESET
    end = WEEKLY_RESET + timedelta(weeks=cfg.weeks)
    n = int((end - start) / SLOT)
    demand = profile.generate(start, n, random.Random(cfg.seed))  # noqa: S311 - synthetic data, not crypto
    clock = FakeClock(start)
    result = SimResult(profile.name)

    five_used = weekly_used = 0.0
    agent_window = agent_week = user_week = agent_week_total = 0.0
    next_five = start + cfg.five_offset
    next_week = start + timedelta(weeks=1)
    obs5: list[SlotObservation] = []
    obsw: list[SlotObservation] = []
    f5: list[SlotForecast] = []
    fw: list[SlotForecast] = []
    f_starts: list[datetime] = []
    history_days = 0.0
    hours = parse_working_hours(cfg.working_hours) if cfg.working_hours else None
    t5 = template_for(hours, FIVE_HOUR) if hours else None
    tw = template_for(hours, SEVEN_DAY) if hours else None
    week_model = None  # the weekly forecast as it was at the last weekly reset (the trend's reference)
    history = UsageHistory.build([])
    runs: list[_Run] = []
    active = False
    # Agents only plan next to an active user when they may work: runs already going, or while-active.
    budget = cfg.budget.sharing_while_active()
    quiet = parse_working_hours(cfg.quiet_hours) if cfg.quiet_hours else None
    closed = blocked_spans(start, end, UTC, quiet, None)  # the whole simulation
    planned_closed: list[BlockedSpan] = []  # what the planner knows of the current week
    sweep = budget.sweep
    closed_i = 0

    for i in range(n):
        t = start + i * SLOT
        clock.set(t)
        evaluating = t >= eval_start
        # ---- resets (read from the simulated "Claude", projected on its grid)
        if t >= next_five:
            five_used = agent_window = 0.0
            next_five += timedelta(hours=5)
        new_week = i == 0 or t >= next_week
        if t >= next_week:
            if next_week > eval_start:
                result.weeks.append(WeekStats(next_week - timedelta(weeks=1), user_week, agent_week_total))
            weekly_used = agent_week = user_week = agent_week_total = 0.0
            next_week += timedelta(weeks=1)
            week_model = fit_baseline(SEVEN_DAY, obsw, clock, template=tw)
        # ---- daily refit of the predictor on what it has seen so far
        if (t.hour == 0 and t.minute == 0) or not f5:
            b5 = fit_baseline(FIVE_HOUR, obs5, clock, template=t5)
            bw = fit_baseline(SEVEN_DAY, obsw, clock, template=tw)
            horizon = t + timedelta(weeks=1, days=1)
            f5, fw = b5.forecast(t, horizon), bw.forecast(t, horizon)
            f_starts = [f.slot_start for f in f5]
            history_days = b5.history_days
            history = UsageHistory.build(obsw)
        # ---- dispatcher (agents only after the warm-up)
        if new_week:
            week_start = next_week - timedelta(weeks=1)
            if cfg.plan_quiet:
                planned_closed = [b for b in closed if b.end > week_start and b.start < next_week]
            sweep = sweep_length(next_week, planned_closed, budget)
        while closed_i < len(closed) and closed[closed_i].end <= t:
            closed_i += 1
        quiet_now = closed_i < len(closed) and closed[closed_i].start <= t
        if quiet_now:
            result.quiet_stops += len(runs)
            runs = []
        if (
            evaluating
            and not quiet_now
            and (runs or (len(runs) < cfg.parallel and (cfg.while_active or not active)))
        ):
            k = bisect.bisect_left(f_starts, t)
            conf = confidence(ConfidenceInputs(history_days, 0.95, False, timedelta(minutes=5))).value
            week_start = next_week - timedelta(weeks=1)
            predicted_so_far = (
                sum(f.p90_pct for f in week_model.forecast(week_start, t)) if week_model else 0.0
            )
            if (
                cfg.span_need
                and (past := span_need(history.past_spans(week_start, t), quantile=cfg.need_quantile))
                is not None
            ):
                predicted_so_far = min(predicted_so_far, past)  # busier than any past week: trend > 1
            trend = usage_trend(user_week, predicted_so_far)
            p = plan(
                PlanInputs(
                    now=t,
                    five_reset=next_five,
                    weekly_reset=next_week,
                    five_used=five_used,
                    weekly_used=weekly_used,
                    five_forecast=f5[k:],
                    weekly_forecast=fw[k:],
                    confidence=conf,
                    user_active=active,
                    weekly_per_five=r,
                    config=budget,
                    weekly_trend=trend,
                    weekly_need=span_need(
                        history.past_spans(min(t + NEAR_TERM, next_week), next_week),
                        quantile=cfg.need_quantile,
                    )
                    if cfg.span_need
                    else None,
                    session_pace=session_pace(obs5[-4:], t) if cfg.session_pace else 0.0,
                    blocked=planned_closed,
                )
            )
            if runs and p.allowed_now < PLAN_EMPTY_PCT:
                result.plan_stops += len(runs)  # the plan has no room left: the runs wrap up
                runs = []
            elif (
                len(runs) < cfg.parallel
                and (cfg.while_active or not active)
                and p.allowed_now / (len(runs) + 1) >= cfg.min_run_pct
            ):
                runs.append(_Run(cap=five_used + p.allowed_now))
                result.runs += 1
        for run in runs:
            if active and not run.shared:
                run.shared = True
                result.runs_through_activity += 1
        # ---- guard rails: hard stops (the kill switch only blocks starts: the dispatcher above)
        week_cap = weekly_cap(next_week - t, replace(cfg.budget, sweep=sweep))
        if runs and (five_used >= cfg.budget.max_five_hour_pct or weekly_used >= week_cap):
            result.hard_stops += len(runs)
            runs = []
        # ---- the agents spend first (conservative), capped by the hard stops
        for run in runs:
            a5 = min(
                cfg.run_rate,
                run.cap - five_used,
                cfg.budget.max_five_hour_pct - five_used,
                (week_cap - weekly_used) / r,
            )
            a5 = max(0.0, a5)
            five_used += a5
            weekly_used += a5 * r
            agent_window += a5
            agent_week += a5 * r
            agent_week_total += a5 * r
            run.slots += 1
        runs = [x for x in runs if five_used < x.cap - EPS and x.slots < cfg.max_run_slots]
        # ---- the user's demand
        d5 = demand[i]
        room5 = max(0.0, 100.0 - five_used)
        roomw = max(0.0, 100.0 - weekly_used) / r
        served = min(d5, room5, roomw)
        if served < d5 - 1e-6:
            bucket = FIVE_HOUR if room5 <= roomw else SEVEN_DAY
            caused = agent_window > 0 if bucket == FIVE_HOUR else agent_week > 0
            if caused and evaluating:
                result.incidents.append(Incident(t, bucket, d5, served))
            elif not caused:
                result.self_blocked += 1
        five_used += served
        weekly_used += served * r
        user_week += served * r
        obs5.append(SlotObservation(t, served))
        obsw.append(SlotObservation(t, served * r))
        active = d5 > 0  # a manual event in the last slot: the activity detector fires
    result.weeks.append(WeekStats(next_week - timedelta(weeks=1), user_week, agent_week_total))
    return result
