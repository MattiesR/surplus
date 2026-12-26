"""The live plan (plan §7.2): gathers the planner's inputs from the store and the collector, then calls the
pure `optimizer.planner.plan`. A thin shell: every number it passes on is logged with the decision.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta

import structlog
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from surplus import preferences
from surplus.clock import Clock
from surplus.collector.reset_watcher import project_reset
from surplus.collector.service import Collector
from surplus.collector.store import latest_readings
from surplus.domain.models import FIVE_HOUR, SEVEN_DAY
from surplus.optimizer.budget import (
    MAX_SWEEP,
    BudgetConfig,
    Conversion,
    usage_trend,
    weekly_per_five_from_fits,
)
from surplus.optimizer.planner import Plan, PlanInputs, anchor_drift, plan
from surplus.optimizer.quiet import blocked_spans
from surplus.predictor.baseline import SlotBasis, SlotForecast
from surplus.predictor.confidence import Confidence, ConfidenceInputs, confidence
from surplus.predictor.cost_model import CoefficientSource, CostModelFit
from surplus.predictor.promotion import (
    BacktestScore,
    ContextualForecaster,
    ForecastModel,
    NearTerm,
    NoContextualModel,
    Verdict,
    evaluate,
    near_term,
)
from surplus.predictor.session import PACE_WINDOW, session_pace
from surplus.predictor.span import NEAR_TERM, UsageHistory, span_need

log = structlog.get_logger(__name__)
WEEK = timedelta(weeks=1)
HOUR = timedelta(hours=1)
# How long a fetched v2 backtest score is reused between plan computations (T-039). A new stored backtest
# refreshes it at once; this only bounds how long a change the collector does not announce can go unseen.
BACKTEST_CACHE_TTL = timedelta(minutes=15)


@dataclass(frozen=True)
class LivePlan:
    plan: Plan | None
    unavailable: str | None  # why there is no plan
    confidence: Confidence | None = None
    conversion: Conversion | None = None
    trend: float = 1.0
    user_active: bool = False
    forecast: tuple[SlotForecast, ...] = ()  # five-hour user usage per slot until the weekly reset
    drift: timedelta | None = None  # the 5-hour reset moved off the previous grid by this much
    near_term: tuple[NearTerm, ...] = ()  # which model forecasts the next 5 h, per bucket (ADR 0029)


def _fitted(fit: CostModelFit | None) -> dict[str, float] | None:
    if fit is None:
        return None
    return {
        f: c.pct_per_weighted_token
        for f, c in fit.coefficients.items()
        if c.source is CoefficientSource.FIT and c.pct_per_weighted_token > 0
    }


@dataclass(frozen=True)
class _CachedScore:
    score: BacktestScore | None
    fetched_at: datetime
    version: int


class BacktestCache:
    """v2's backtest score per bucket, kept between plan computations (T-039).

    The score is computed on demand (owner decision T-015 r12 Q1), and every plan asks for it twice: once per
    bucket, after every ingest tick and on every dashboard, Telegram and chat request. It only changes when a
    backtest runs, so it is fetched again when the collector stored a new backtest run (`version` moved), when
    it is older than `ttl`, when the clock went backwards, or after `clear()` (the user changes the model by
    hand). Only the score is kept:
    the gate (`promotion.evaluate`) still runs on every plan against the current time, so the 24-hour age
    limit and the 4-week coverage rule are exact. A failed fetch is not cached.
    """

    def __init__(
        self,
        model: ContextualForecaster,
        clock: Clock,
        version: Callable[[], int],
        ttl: timedelta = BACKTEST_CACHE_TTL,
    ) -> None:
        self.model, self.clock, self.version, self.ttl = model, clock, version, ttl
        self._entries: dict[str, _CachedScore] = {}
        self._lock = threading.Lock()  # plans run in worker threads; one fetch per bucket at a time

    def get(self, bucket: str) -> BacktestScore | None:
        with self._lock:
            now, version = self.clock.now(), self.version()
            entry = self._entries.get(bucket)
            why = self._stale(entry, now, version)
            if entry is not None and why is None:
                return entry.score
            score = self.model.backtest(bucket)
            self._entries[bucket] = _CachedScore(score, now, version)
            log.info(
                "plan.backtest_fetched",
                bucket=bucket,
                reason=why,
                computed_at=None if score is None else score.computed_at.isoformat(),
                points=None if score is None else score.points,
            )
            return score

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()

    def _stale(self, entry: _CachedScore | None, now: datetime, version: int) -> str | None:
        if entry is None:
            return "not cached"
        if entry.version != version:
            return "new backtest stored"
        if now < entry.fetched_at:
            return "clock went backwards"
        if now - entry.fetched_at >= self.ttl:
            return "expired"
        return None


class PlanService:
    def __init__(
        self,
        sm: sessionmaker[Session],
        clock: Clock,
        collector: Collector,
        contextual: ContextualForecaster | None = None,
    ) -> None:
        self.sm, self.clock, self.collector = sm, clock, collector
        self.contextual: ContextualForecaster = contextual or NoContextualModel()
        self.backtests = BacktestCache(self.contextual, clock, lambda: collector.backtest_version)
        self._previous: Plan | None = None
        self._turn = threading.Lock()
        self._last: dict[bool, tuple[float, LivePlan]] = {}  # per `agents_running`: when it began, the plan

    def backtest(self, bucket: str) -> tuple[BacktestScore | None, Verdict]:
        """v2's latest backtest for `bucket`, and whether v2 may forecast its near term now (plan §6.2).
        The score may come from the cache; the verdict is always evaluated now."""
        score = self.backtests.get(bucket)
        return score, evaluate(score, self.clock.now())

    def verdict(self, bucket: str) -> Verdict:
        return self.backtest(bucket)[1]

    def _near_term(
        self, bucket: str, v1: list[SlotForecast], preferred: ForecastModel, now: datetime, until: datetime
    ) -> NearTerm:
        """`now` is the moment `v1` starts: a later one could be in the next slot, and v2 would miss one."""
        verdict = self.verdict(bucket)
        v2 = (
            self.contextual.forecast(bucket, now, min(now + NEAR_TERM, until))
            if preferred is ForecastModel.V2 and verdict.eligible
            else None
        )
        choice = near_term(bucket, v1, v2, preferred, verdict, now)
        log.info(
            "plan.near_term",
            bucket=bucket,
            preferred=choice.preferred.value,
            live=choice.live.value,
            reasons=list(choice.reasons),
        )
        if choice.live is ForecastModel.V2:
            self._store_v2(choice)
        return choice

    def _store_v2(self, choice: NearTerm) -> None:
        """Keep what the live v2 forecast, so that it can be scored later. The plan sets agents' hard stops,
        so a database error here is logged and never costs the plan."""
        used = [f for f in choice.forecast if f.basis is SlotBasis.CONTEXTUAL]
        try:
            self.collector.store_contextual_forecast(choice.bucket, used)
        except SQLAlchemyError as exc:
            log.warning("plan.v2_store_failed", bucket=choice.bucket, error=str(exc))

    def current(self, agents_running: bool = False) -> LivePlan:
        """`agents_running`: plan for automatic runs that go on next to an active user (ADR 0038): the current
        window keeps its normal reserve, as with while-active, so activity alone does not empty the plan.

        One at a time: a plan reads weeks of usage, and several at once took ten times as long and used up the
        database's connections. Whoever waited here shares a plan that began after they asked, so it is never
        older than their question."""
        asked = time.monotonic()
        with self._turn:
            if (last := self._last.get(agents_running)) and last[0] > asked:
                return last[1]
            began = time.monotonic()
            live = self._compute(agents_running)
            self._last[agents_running] = (began, live)
            return live

    def _compute(self, agents_running: bool) -> LivePlan:
        now = self.clock.now()
        with self.sm() as session:
            readings = {r.bucket: r for r in latest_readings(session)}
            target = preferences.weekly_target(session)
            while_active = preferences.run_while_active(session)
            risk = preferences.forecast_risk(session)
            preferred = preferences.forecast_model(session)
            quiet = preferences.get_quiet_hours(session)
            holiday = preferences.get_holiday(session, now)
        quantile = preferences.RISK_QUANTILE[risk]
        five, week = readings.get(FIVE_HOUR), readings.get(SEVEN_DAY)
        missing = [
            name for name, r in (("5-hour", five), ("weekly", week)) if r is None or r.resets_at is None
        ]
        if missing or five is None or week is None or five.resets_at is None or week.resets_at is None:
            return LivePlan(None, f"no {' or '.join(missing)} reading with a reset time from Claude yet")

        m5, mw = self.collector.forecast_model(FIVE_HOUR), self.collector.forecast_model(SEVEN_DAY)
        weekly_reset = project_reset(week.resets_at, SEVEN_DAY, now)  # reported reset + k x period
        near5 = self._near_term(FIVE_HOUR, m5.forecast(now, weekly_reset), preferred, now, weekly_reset)
        nearw = self._near_term(SEVEN_DAY, mw.forecast(now, weekly_reset), preferred, now, weekly_reset)
        f5, fw = list(near5.forecast), list(nearw.forecast)

        fit5, fitw = self.collector.cost_model(FIVE_HOUR), self.collector.cost_model(SEVEN_DAY)
        conf = confidence(
            ConfidenceInputs(
                history_days=min(m5.confidence_days, mw.confidence_days),
                r_squared=fit5.r2 if fit5 else None,
                cost_low_confidence=fit5.low_confidence if fit5 else True,
                reading_age=now - min(five.ts, week.ts),
            )
        )
        trustworthy = bool(fit5 and fitw and not fit5.low_confidence and not fitw.low_confidence)
        # Claude's own two readings beat any estimate of their ratio (ADR 0025).
        conversion = self.collector.measured_conversion() or weekly_per_five_from_fits(
            _fitted(fit5), _fitted(fitw), trustworthy
        )
        history = self.collector.usage_history(SEVEN_DAY)
        need = span_need(
            history.past_spans(min(now + NEAR_TERM, weekly_reset), weekly_reset), quantile=quantile
        )
        trend = self._trend(weekly_reset, history, quantile)
        activity = self.collector.activity()
        pace = self._session_pace(now) if activity.active else 0.0
        budget = BudgetConfig.for_target(target)
        # From before the earliest sweep start, so the sweep does not move while the week runs out (ADR 0047).
        closed_from = min(now, weekly_reset - MAX_SWEEP)
        p = plan(
            PlanInputs(
                now=now,
                five_reset=five.resets_at,
                weekly_reset=weekly_reset,
                five_used=five.used_pct,
                weekly_used=week.used_pct,
                five_forecast=f5,
                weekly_forecast=fw,
                confidence=conf.value,
                user_active=activity.active,
                weekly_per_five=conversion.weekly_per_five,
                weekly_trend=trend,
                config=budget.sharing_while_active() if while_active or agents_running else budget,
                weekly_need=need,
                session_pace=pace,
                blocked=blocked_spans(
                    closed_from, weekly_reset, self.collector.settings.tz(), quiet, holiday
                ),
            )
        )
        drift = anchor_drift(self._previous, five.resets_at)
        if drift is not None:
            log.info("plan.resynced", drift_s=drift.total_seconds(), anchor=five.resets_at.isoformat())
        self._previous = p
        log.info(
            "plan.computed",
            allowed_now=round(p.allowed_now, 2),
            weekly_surplus=round(p.weekly.surplus, 2),
            windows=len(p.windows),
            confidence=round(conf.value, 3),
            weekly_per_five=conversion.weekly_per_five,
            conversion=conversion.source,
            trend=round(trend, 2),
            user_active=activity.active,
            session_pace=round(pace, 2),
            run_while_active=while_active,
            agents_running=agents_running,
            five_used=five.used_pct,
            weekly_used=week.used_pct,
            weekly_target=target,
            forecast_risk=risk,
            weekly_need=None if need is None else round(need, 2),
            weekly_cap=p.weekly.cap,
            sweep_hours=round(p.sweep / HOUR, 1),
            blocked_now=p.blocked_now,
            open_hours=round(sum((w.end - w.start) / HOUR * w.open_share for w in p.windows), 1),
            near_term={c.bucket: c.live.value for c in (near5, nearw)},
        )
        return LivePlan(p, None, conf, conversion, trend, activity.active, tuple(f5), drift, (near5, nearw))

    def _session_pace(self, now: datetime) -> float:
        """The active user's pace in pp5 per slot (ADR 0046), from fresh observations: the ones behind the
        forecast are up to an hour old. An extra hour covers the reading before the first slot."""
        recent = self.collector.user_observations(FIVE_HOUR, PACE_WINDOW + HOUR)
        return session_pace(recent, now)

    def _trend(self, weekly_reset: datetime, history: UsageHistory, quantile: float | None = None) -> float:
        """This week's user usage so far against the forecast made at the week's start, or against the most
        any past week had used by this point, whichever is lower (ADR 0022)."""
        week_start = weekly_reset - WEEK
        now = self.clock.now()
        if now - week_start < timedelta(hours=1):
            return 1.0
        observed = sum(
            o.manual_pct for o in self.collector.user_observations(SEVEN_DAY) if o.slot_start >= week_start
        )
        reference = self.collector.week_start_model(SEVEN_DAY, week_start)
        predicted = sum(f.p90_pct for f in reference.forecast(week_start, now))
        past = span_need(history.past_spans(week_start, now), quantile=quantile)
        if past is not None:
            predicted = min(predicted, past)
        return usage_trend(observed, predicted)
