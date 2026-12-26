"""Collector service: the I/O shell around the pure collector core.

Runs inside `surplusd`: ingests logs and the status-line spool every tick, runs the Reset Watcher's probe on
schedule, and answers the dashboard's queries.
"""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import threading
from collections.abc import Awaitable, Callable, Sequence
from datetime import datetime, timedelta

import structlog
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from surplus.clock import Clock, FakeClock
from surplus.collector import reset_watcher
from surplus.collector.calendar_feed import CalendarFeed
from surplus.collector.forecast_store import (
    latest_backtest,
    latest_backtest_at,
    prune_forecasts,
    save_backtest,
    save_contextual,
    save_forecast,
    stored_forecasts,
)
from surplus.collector.sources.message import MessageError, send_message
from surplus.collector.sources.probe import ProbeError, run_probe
from surplus.collector.sources.statusline import ingest_spool
from surplus.collector.split import (
    SeriesPoint,
    Split,
    SurfacePoint,
    WeightedEvent,
    hourly_series,
    weekly_split,
)
from surplus.collector.store import (
    IngestStats,
    buckets_with_readings,
    cost_model_buckets,
    cost_model_history,
    cost_model_inputs,
    fullest_breakdown,
    ingest_logs,
    insert_events,
    insert_readings,
    insert_snapshot,
    last_manual_event_at,
    latest_cost_model,
    latest_cost_model_fit_at,
    latest_readings,
    latest_reset_reading,
    mark_source,
    observation_inputs,
    observation_version,
    save_cost_model,
    usage_totals,
    weekly_readings,
    weekly_reset_reports,
)
from surplus.config import Paths, Settings
from surplus.db.models import SourceStatusRow, SurfaceReadingRow, UsageEventRow
from surplus.domain.events import Event, EventBus
from surplus.domain.models import (
    FIVE_HOUR,
    SEVEN_DAY,
    LimitReading,
    ReadingSource,
    ResetMessage,
    SurfaceShare,
    TokenCounts,
    UsageSnapshot,
)
from surplus.optimizer.budget import WEEKLY_PER_FIVE_PRIOR, Conversion, weekly_per_five_measured
from surplus.predictor.activity import RECENT_JUMP, Activity, ReadingRise, user_activity
from surplus.predictor.backtest import (
    BACKTEST_WEEKS,
    V2,
    V2_STORED,
    BacktestReport,
    backtest,
    stored_loss,
    with_stored,
)
from surplus.predictor.baseline import (
    SeasonalBaseline,
    SlotForecast,
    SlotObservation,
    fit_baseline,
    slot_floor,
)
from surplus.predictor.busy import BusyTimes
from surplus.predictor.context import ForecastContext, busy_slots
from surplus.predictor.contextual import DEFAULT_BOOST, BoostConfig
from surplus.predictor.cost_model import (
    CostModelFit,
    build_windows,
    estimate_pct,
    fit_cost_model,
    with_surface_invisible,
)
from surplus.predictor.observations import (
    CostedEvent,
    estimated_slot_observations,
    paired_rises,
    user_slot_observations,
)
from surplus.predictor.span import UsageHistory
from surplus.predictor.spend import SpendSource, Weigh, split_weights
from surplus.predictor.template import WorkingHours, template_for
from surplus.preferences import (
    calendar_scored,
    get_calendar,
    get_days_off,
    get_working_hours,
    last_reset_message,
    reset_message_enabled,
    set_calendar_scored,
    set_last_reset_message,
)
from surplus.utilisation import WeekUse, recorded_since, scaled_split, week_use

log = structlog.get_logger(__name__)

ProbeFn = Callable[[], Awaitable[UsageSnapshot]]
MessageFn = Callable[[], Awaitable[ResetMessage]]

# Before a reset message a zero-quota probe confirms that it is needed; a check that ends without a message
# (the probe failed, or this login has no subscription limits) is not repeated before this.
RESET_CHECK_EVERY = timedelta(minutes=5)

# Cost model (plan §5.3): refit nightly on the last four weeks of windows.
COST_MODEL_REFIT_EVERY = timedelta(hours=24)
COST_MODEL_HISTORY = timedelta(days=28)
# Seasonal baseline (plan §6.1): fitted on 8 weeks (decay half-life 3 weeks), refitted hourly.
FORECAST_HISTORY = timedelta(weeks=8)
FORECAST_REFIT_EVERY = timedelta(hours=1)
CONVERSION_HISTORY = timedelta(weeks=4)  # recent enough for today's plan and model mix
CONVERSION_REFRESH = timedelta(hours=1)
# Every fit stores what it forecast for the next 5 hours, the backtest horizon (ADR 0028).
FORECAST_STORE_HORIZON = timedelta(hours=5)
# A live v2 forecasts anew on every plan. One an hour is stored, as often as v1, so that both models' stored
# forecasts were made equally long before the slots they are scored on.
CONTEXTUAL_STORE_EVERY = FORECAST_REFIT_EVERY
# Stored forecasts are deleted after 8 weeks: twice what the backtest reads, and as long as the history the
# models are fitted on (ADR 0028). Must stay longer than BACKTEST_WEEKS plus FORECAST_STORE_HORIZON.
FORECAST_RETENTION = timedelta(weeks=8)
FORECAST_PRUNE_EVERY = timedelta(hours=24)
# Backtest v1 against v2 (plan §6.2) once a day, for the buckets the plan uses.
BACKTEST_EVERY = timedelta(hours=23)  # below MAX_BACKTEST_AGE, or v2 drops out until the new one is ready
BACKTEST_BUCKETS = (FIVE_HOUR, SEVEN_DAY)
# A backtest started by hand (dashboard) waits this long after the previous one: new data only arrives per
# 15-minute slot, and each run refits v2 on 4 weeks of history (CPU only, never quota).
BACKTEST_MANUAL_COOLDOWN = timedelta(minutes=5)


class BacktestBusyError(Exception):
    """A backtest is already running."""


class BacktestCooldownError(Exception):
    """The previous backtest is too recent for another one by hand."""

    def __init__(self, ready_at: datetime) -> None:
        minutes = int(BACKTEST_MANUAL_COOLDOWN.total_seconds() // 60)
        super().__init__(f"the last backtest is less than {minutes} minutes old")
        self.ready_at = ready_at


class Collector:
    def __init__(
        self,
        sm: sessionmaker[Session],
        paths: Paths,
        settings: Settings,
        clock: Clock,
        bus: EventBus,
        probe: ProbeFn | None = None,
        message: MessageFn | None = None,
        calendar: CalendarFeed | None = None,
    ) -> None:
        self.sm, self.paths, self.settings, self.clock, self.bus = sm, paths, settings, clock, bus
        self.calendar = calendar  # busy times for v2 (ADR 0048); runs in its own loop
        self._calendar_tried: str | None = None  # the calendar the last backtest attempt used
        self._probe: ProbeFn = probe or (
            lambda: run_probe(settings.claude_bin, clock, settings.probe_timeout_seconds)
        )
        self._message: MessageFn = message or (
            lambda: send_message(
                settings.claude_bin, paths.data_dir / "message", clock, settings.probe_timeout_seconds
            )
        )
        self._reset_check_at: datetime | None = None
        self.last_probe_at: datetime | None = None
        self._probe_lock = asyncio.Lock()
        # A fit without coefficients stores nothing; remember the attempt so it is not retried every tick.
        self.last_cost_fit_at: datetime | None = None
        self.last_backtest_at: datetime | None = None
        self._split_source: SpendSource | None = None  # logged when it changes
        # Goes up after every stored backtest run, so cached v2 backtest scores know to refresh (T-039).
        self.backtest_version = 0
        self.last_prune_at: datetime | None = None
        self.backtest_boost: BoostConfig = DEFAULT_BOOST
        self._backtest_lock = threading.Lock()  # the daily job and the dashboard button never overlap
        self._contextual_store_lock = threading.Lock()  # plans run in worker threads; check, then insert
        self._baselines: dict[str, SeasonalBaseline] = {}
        self._observations: dict[tuple[str, timedelta], tuple[tuple[object, ...], list[SlotObservation]]] = {}
        self._histories: dict[str, UsageHistory] = {}
        self._conversion: tuple[datetime, Conversion | None] | None = None
        self.after_ingest: list[Callable[[], Awaitable[object]]] = []

    # ------------------------------------------------------------------ ingestion

    def ingest_once(self) -> IngestStats:
        stats = ingest_logs(self.sm, self.paths.log_roots, self.clock)
        spooled = ingest_spool(self.sm, self.paths.statusline_spool, self.clock)
        if stats.events_inserted or spooled:
            self.bus.publish(Event("usage.updated", {"events": stats.events_inserted, "readings": spooled}))
        return stats

    async def probe_once(self) -> UsageSnapshot | None:
        async with self._probe_lock:
            now = self.clock.now()
            with self.sm() as session:
                before = reset_watcher.expectations(latest_readings(session))
            try:
                snap = await self._probe()
            except (ProbeError, OSError) as exc:
                log.warning("probe.failed", error=str(exc))
                with self.sm.begin() as session:
                    mark_source(session, "probe", now, str(exc))
                self.last_probe_at = now
                self.bus.publish(Event("source.error", {"source": "probe", "error": str(exc)}))
                return None
            shifts = reset_watcher.detect_shifts(before, snap.readings)
            with self.sm.begin() as session:
                insert_snapshot(session, snap)
                mark_source(session, "probe", now)
            self.last_probe_at = now
            for s in shifts:
                log.info(
                    "reset.shift",
                    bucket=s.bucket,
                    expected=s.expected.isoformat(),
                    reported=s.reported.isoformat(),
                )
                self.bus.publish(
                    Event(
                        "reset.shifted",
                        {
                            "bucket": s.bucket,
                            "expected": s.expected.isoformat(),
                            "reported": s.reported.isoformat(),
                        },
                    )
                )
            self.bus.publish(Event("limits.updated", {"source": "probe"}))
            return snap

    def resets_to_ask(self) -> tuple[str, ...]:
        """The buckets worth one message, because Claude reports no reset time for them (ADR 0040).

        Empty while the user has the message switched off. Nothing else about the user's settings matters:
        automatic runs, a pause, quiet hours and the backlog do not hold it back.
        """
        with self.sm() as session:
            if not reset_message_enabled(session):
                return ()
            probe = session.get(SourceStatusRow, "probe")
            return reset_watcher.reset_message_due(
                self.clock.now(),
                latest_readings(session),
                probe.last_ok_at if probe else None,
                last_reset_message(session)[0],
            )

    async def ask_reset_time(self) -> bool:
        """Send Claude one short message when that is what it takes to learn the reset times (ADR 0040).

        True when the readings may have changed. Costs a little quota, so a free probe first confirms that
        it is needed, and the attempt is stored before it is made: a crash or restart never repeats it.
        """
        now = self.clock.now()
        if not self.resets_to_ask():
            return False
        if self._reset_check_at is not None and now - self._reset_check_at < RESET_CHECK_EVERY:
            return False
        self._reset_check_at = now
        snap = await self.probe_once()
        if snap is None:
            return False
        if not snap.limits_available or snap.subscription_type is None:
            log.info("reset_message.skipped", reason="this login reports no subscription limits")
            return False
        buckets = self.resets_to_ask()
        if not buckets:
            return True  # the probe brought the answer, or the user just switched this off
        with self.sm.begin() as session:
            set_last_reset_message(session, now)
        log.info("reset_message.sending", buckets=list(buckets))
        try:
            answer = await self._message()
        except (MessageError, OSError) as exc:
            log.warning("reset_message.failed", buckets=list(buckets), error=str(exc))
            with self.sm.begin() as session:
                set_last_reset_message(session, now, str(exc)[:300])
            self.bus.publish(Event("limits.updated", {"source": "message"}))
            return False
        with self.sm.begin() as session:
            insert_events(session, answer.usage)  # Surplus's own spend, never the user's
        await self.probe_once()
        with self.sm() as session:
            probe = session.get(SourceStatusRow, "probe")
            missing = reset_watcher.unreported_resets(
                latest_readings(session), probe.last_ok_at if probe else None
            )
        # The probe has the exact percentages; the answer itself fills in what the probe does not report yet.
        extra = [
            r.model_copy(update={"ts": self.clock.now()})
            for r in answer.readings
            if r.bucket in missing and r.resets_at is not None
        ]
        still = sorted(set(missing) - {r.bucket for r in extra})
        with self.sm.begin() as session:
            insert_readings(session, extra)
            if still:
                set_last_reset_message(
                    session, now, f"Claude still reports no reset time for {', '.join(still)}"
                )
        log.info(
            "reset_message.sent",
            buckets=list(buckets),
            from_answer=[r.bucket for r in extra],
            still_missing=still,
            tokens=sum(e.tokens.total for e in answer.usage),
        )
        self.bus.publish(Event("limits.updated", {"source": "message"}))
        return True

    def add_manual_reading(self, bucket: str, used_pct: float) -> LimitReading:
        """Manual calibration (source D). Never carries a reset time: those are only read from Claude."""
        reading = LimitReading(
            ts=self.clock.now(), bucket=bucket, used_pct=used_pct, resets_at=None, source=ReadingSource.MANUAL
        )
        with self.sm.begin() as session:
            insert_readings(session, [reading])
            mark_source(session, "manual", reading.ts)
        self.bus.publish(Event("limits.updated", {"source": "manual"}))
        return reading

    async def run_forever(self) -> None:
        """The collector part of the daemon's tick loop."""
        while True:
            try:
                await asyncio.to_thread(self.ingest_once)
                for hook in self.after_ingest:  # the dispatcher: the kill switch acts on fresh logs
                    try:
                        await hook()
                    except Exception:
                        log.exception("collector.after_ingest_failed")
                with self.sm() as session:
                    latest = latest_readings(session)
                due = reset_watcher.next_probe_at(
                    self.clock.now(),
                    self.last_probe_at,
                    latest,
                    timedelta(seconds=self.settings.probe_interval_seconds),
                )
                if due <= self.clock.now():
                    await self.probe_once()
                if self.cost_model_due():
                    await asyncio.to_thread(self.refit_cost_models)
                if self.backtest_due() and not self.backtest_running:
                    with contextlib.suppress(BacktestBusyError):  # started by hand in the meantime
                        await asyncio.to_thread(self.run_backtests)
                if self.prune_due():
                    await asyncio.to_thread(self.prune_stored_forecasts)
            except Exception:  # the loop must survive anything; errors are logged with context
                log.exception("collector.tick_failed")
            await asyncio.sleep(self.settings.tick_seconds)

    # ------------------------------------------------------------------ cost model

    def cost_model_due(self) -> bool:
        last = self.last_cost_fit_attempt()
        return last is None or self.clock.now() - last >= COST_MODEL_REFIT_EVERY

    def refit_cost_models(self) -> list[CostModelFit]:
        """Fit and store the cost model for every bucket with recent readings (plan §5.3)."""
        now = self.clock.now()
        start = now - COST_MODEL_HISTORY
        fits: list[CostModelFit] = []
        self.last_cost_fit_at = now
        with self.sm.begin() as session:
            for bucket in buckets_with_readings(session, start):
                readings, events = cost_model_inputs(session, bucket, start, now)
                windows = build_windows(bucket, readings, events)
                weekly = bucket != FIVE_HOUR
                if bucket == SEVEN_DAY:
                    # The probe's surface breakdown is of the whole weekly limit (spike 2, ADR 0027).
                    _, surfaces = self._surface_history(session, start)
                    windows = with_surface_invisible(windows, surfaces)
                fit = fit_cost_model(bucket, windows, self.clock, drop_invisible=weekly)
                stored = save_cost_model(session, fit)
                log.info(
                    "cost_model.fitted",
                    bucket=bucket,
                    readings=len(readings),
                    events=len(events),
                    windows=fit.n_windows,
                    r2=fit.r2,
                    low_confidence=fit.low_confidence,
                    reasons=list(fit.reasons),
                    coefficients={f: c.pct_per_weighted_token for f, c in fit.coefficients.items()},
                    stored=stored,
                )
                fits.append(fit)
        if fits:
            self.bus.publish(Event("cost_model.fitted", {"buckets": [f.bucket for f in fits]}))
        return fits

    def cost_model(self, bucket: str) -> CostModelFit | None:
        with self.sm() as session:
            return latest_cost_model(session, bucket)

    def cost_models(self) -> list[CostModelFit]:
        """The latest stored fit of every bucket that has one."""
        with self.sm() as session:
            fits = [latest_cost_model(session, b) for b in cost_model_buckets(session)]
        return [f for f in fits if f is not None]

    def cost_model_history(self, days: int) -> list[CostModelFit]:
        """Every fit stored in the last `days` days, per bucket and oldest first."""
        with self.sm() as session:
            return cost_model_history(session, self.clock.now() - timedelta(days=days))

    def last_cost_fit_attempt(self) -> datetime | None:
        """When a refit last ran (stored or in this process; a fit without coefficients stores nothing)."""
        with self.sm() as session:
            stored = latest_cost_model_fit_at(session)
        attempts = [t for t in (stored, self.last_cost_fit_at) if t is not None]
        return max(attempts) if attempts else None

    # ------------------------------------------------------------------ predictor inputs (plan §6)

    def user_observations(self, bucket: str, history: timedelta = FORECAST_HISTORY) -> list[SlotObservation]:
        """Per-slot user usage of `bucket` over the last `history` (ADR 0011), plus slots without readings
        estimated from the Claude Code logs (ADR 0022). Kept until there is new data or the slot ends: one
        plan asks for the same weeks several times, and so does every open page."""
        now = self.clock.now()
        with self.sm() as session:
            version = (slot_floor(now), *observation_version(session, now))
        known = self._observations.get((bucket, history))
        if known is None or known[0] != version:
            known = (version, self._observe(bucket, history, now))
            self._observations[bucket, history] = known
        return list(known[1])

    def _observe(self, bucket: str, history: timedelta, now: datetime) -> list[SlotObservation]:
        with self.sm() as session:
            readings, raw = observation_inputs(session, bucket, now - history, now)
            fit = latest_cost_model(session, bucket)
            backfill = self._backfill_estimator(session, bucket)
        events = [
            CostedEvent(ts, estimate_pct(fit, [(model, tokens)]) if fit else None, agent)
            for ts, model, tokens, agent in raw
        ]
        measured = user_slot_observations(bucket, readings, events, now)
        first_manual = min((ts for ts, _, _, agent in raw if not agent), default=None)
        if backfill is None or first_manual is None:
            return measured
        estimated = estimated_slot_observations(
            [CostedEvent(ts, backfill(model, tokens), agent) for ts, model, tokens, agent in raw],
            [o.slot_start for o in measured],
            first_manual,
            now,
        )
        return sorted(measured + estimated, key=lambda o: o.slot_start)

    def measured_conversion(self) -> Conversion | None:
        """ppw per pp5 from the last `CONVERSION_HISTORY` of paired readings (ADR 0025), cached an hour."""
        now = self.clock.now()
        if self._conversion is not None and now - self._conversion[0] < CONVERSION_REFRESH:
            return self._conversion[1]
        with self.sm() as session:
            five, _ = observation_inputs(session, FIVE_HOUR, now - CONVERSION_HISTORY, now, events=False)
            week, _ = observation_inputs(session, SEVEN_DAY, now - CONVERSION_HISTORY, now, events=False)
        conv = weekly_per_five_measured(paired_rises(five, week))
        self._conversion = (now, conv)
        return conv

    def _backfill_estimator(
        self, session: Session, bucket: str
    ) -> Callable[[str, TokenCounts], float | None] | None:
        """Tokens → % of `bucket` for log-only slots, from a trustworthy cost model only (ADR 0022).

        The weekly fit needs many weeks to become trustworthy; until then the 5-hour fit times the measured
        conversion (ADR 0025), else the conversion prior, stands in. Without a trustworthy model there is no
        backfill.
        """
        fit = latest_cost_model(session, bucket)
        if fit is not None and not fit.low_confidence:
            own = fit
            return lambda model, tokens: estimate_pct(own, [(model, tokens)])
        if bucket != FIVE_HOUR:
            five = latest_cost_model(session, FIVE_HOUR)
            if five is not None and not five.low_confidence:
                measured = self.measured_conversion()
                ratio = measured.weekly_per_five if measured else WEEKLY_PER_FIVE_PRIOR

                def via_five(model: str, tokens: TokenCounts) -> float | None:
                    pct = estimate_pct(five, [(model, tokens)])
                    return None if pct is None else pct * ratio

                return via_five
        return None

    def working_hours(self) -> WorkingHours | None:
        with self.sm() as session:
            return get_working_hours(session)

    def forecast_context(self) -> ForecastContext:
        """The user's days off and calendar busy times, for v2 only (ADR 0049)."""
        with self.sm() as session:
            days_off = get_days_off(session)
            calendar = get_calendar(session)
        return ForecastContext(days_off, busy_slots(calendar.spans) if calendar else frozenset())

    def _template(self, bucket: str) -> tuple[str, list[float] | None]:
        hours = self.working_hours()
        return (hours.spec if hours else ""), (template_for(hours, bucket) if hours else None)

    def forecast_model(self, bucket: str) -> SeasonalBaseline:
        """The seasonal baseline for `bucket`, refitted at most every FORECAST_REFIT_EVERY, and at once
        when the working-hours template changes."""
        now = self.clock.now()
        spec, template = self._template(bucket)
        key = f"{bucket}|{spec}"
        cached = self._baselines.get(key)
        if cached is not None and now - cached.fitted_at < FORECAST_REFIT_EVERY:
            return cached
        obs = self.user_observations(bucket)
        model = fit_baseline(bucket, obs, self.clock, self.settings.tz(), template)
        for old in [k for k in self._baselines if k.startswith(f"{bucket}|")]:
            del self._baselines[old]
        self._baselines[key] = model
        self._histories[bucket] = UsageHistory.build(obs)
        with self.sm.begin() as session:
            stored = save_forecast(session, model, model.forecast(now, now + FORECAST_STORE_HORIZON))
        log.info(
            "forecast.fitted",
            bucket=bucket,
            observations=len(obs),
            history_days=round(model.history_days, 2),
            cold_start=model.cold_start,
            template=spec or None,
            stored_slots=stored,
        )
        return model

    def store_contextual_forecast(self, bucket: str, slots: Sequence[SlotForecast]) -> int:
        """Store the near-term forecast of v2 that the live plan uses, at most once per
        CONTEXTUAL_STORE_EVERY and bucket (plans run every tick and on every page load). The stored times
        decide, so a restart does not store early. Returns the number of slot rows stored."""
        history_days = self.forecast_model(bucket).history_days  # v2 reads the same observations
        with self._contextual_store_lock, self.sm.begin() as session:
            now = self.clock.now()
            stored = save_contextual(session, bucket, now, history_days, slots, CONTEXTUAL_STORE_EVERY)
        if stored:
            log.info("forecast.v2_stored", bucket=bucket, stored_slots=stored)
        return stored

    def usage_history(self, bucket: str) -> UsageHistory:
        """The observations behind the current forecast, for whole-week stretches (ADR 0022)."""
        self.forecast_model(bucket)
        return self._histories[bucket]

    def week_start_model(self, bucket: str, week_start: datetime) -> SeasonalBaseline:
        """The baseline as it was at the start of this week: the reference of the weekly trend (ADR 0012).
        A model refitted during the week already contains the week, so it would always look "as forecast"."""
        spec, template = self._template(bucket)
        key = f"{bucket}@{week_start.isoformat()}|{spec}"
        cached = self._baselines.get(key)
        if cached is not None:
            return cached
        obs = [o for o in self.user_observations(bucket) if o.slot_start < week_start]
        model = fit_baseline(bucket, obs, FakeClock(week_start), self.settings.tz(), template)
        for old in [k for k in self._baselines if k.startswith(f"{bucket}@")]:
            del self._baselines[old]
        self._baselines[key] = model
        return model

    # ------------------------------------------------------------------ backtest (plan §6.2)

    def _last_backtest_attempt(self) -> datetime | None:
        with self.sm() as session:
            stored = latest_backtest_at(session)
        attempts = [t for t in (stored, self.last_backtest_at) if t is not None]
        return max(attempts, default=None)

    def backtest_due(self) -> bool:
        """Daily, and once as soon as a calendar can be used that v2 was not scored with yet."""
        last = self._last_backtest_attempt()
        if last is None or self.clock.now() - last >= BACKTEST_EVERY:
            return True
        calendar = self.calendar.current() if self.calendar else None
        if calendar is None or calendar[0] == self._calendar_tried:
            return False
        with self.sm() as session:
            return calendar_scored(session) != calendar[0]

    def scored_calendar(self) -> tuple[str, BusyTimes] | None:
        """The user's calendar, if it can be used now and the latest backtest scored v2 with this one."""
        calendar = self.calendar.current() if self.calendar else None
        if calendar is None:
            return None
        with self.sm() as session:
            return calendar if calendar_scored(session) == calendar[0] else None

    @property
    def backtest_running(self) -> bool:
        return self._backtest_lock.locked()

    def backtest_ready_at(self) -> datetime | None:
        """When a backtest may be started by hand again; None if it may start now (cooldown only)."""
        last = self._last_backtest_attempt()
        if last is None or self.clock.now() - last >= BACKTEST_MANUAL_COOLDOWN:
            return None
        return last + BACKTEST_MANUAL_COOLDOWN

    def run_backtests_now(self) -> list[BacktestReport]:
        """The dashboard's "Run now": the daily backtest, at once, unless one runs or ran minutes ago."""
        if self.backtest_running:
            raise BacktestBusyError("a backtest is already running")
        ready_at = self.backtest_ready_at()
        if ready_at is not None:
            raise BacktestCooldownError(ready_at)
        log.info("forecast.backtest_requested", by="user")
        return self.run_backtests()

    def run_backtests(self) -> list[BacktestReport]:
        """Backtest v1 against v2 over the last 4 weeks, score the stored forecasts of both, store the
        scores. v2 has stored forecasts only from when it was live; without any there is no `v2_stored` score.

        Raises `BacktestBusyError` if another backtest is running (one at a time, whoever started it)."""
        if not self._backtest_lock.acquire(blocking=False):
            raise BacktestBusyError("a backtest is already running")
        try:
            return self._run_backtests()
        finally:
            self._backtest_lock.release()

    def _run_backtests(self) -> list[BacktestReport]:
        now = self.clock.now()
        self.last_backtest_at = now
        calendar = self.calendar.current() if self.calendar else None
        scored, busy = calendar or (None, None)
        self._calendar_tried = scored  # before the work: a failure waits for the next daily run
        reports: list[BacktestReport] = []
        context = self.forecast_context()
        for bucket in BACKTEST_BUCKETS:
            obs = self.user_observations(bucket)
            _, template = self._template(bucket)
            report = backtest(
                bucket,
                obs,
                now,
                self.settings.tz(),
                template,
                boost=self.backtest_boost,
                busy=busy,
                context=context,
            )
            with self.sm.begin() as session:
                since = now - timedelta(weeks=BACKTEST_WEEKS)
                stored = stored_forecasts(session, bucket, since, now)
                report = with_stored(report, stored_loss(stored, obs, now))
                stored_v2 = stored_forecasts(session, bucket, since, now, model=V2)
                if stored_v2:
                    report = with_stored(report, stored_loss(stored_v2, obs, now, model=V2_STORED))
                save_backtest(session, report)
            log.info(
                "forecast.backtest",
                bucket=bucket,
                observations=len(obs),
                v2_better=report.v2_better,
                calendar=busy is not None,
                scores={
                    s.model: {"p50": s.p50_loss, "p90": s.p90_loss, "points": s.points} for s in report.scores
                },
            )
            reports.append(report)
        with self.sm.begin() as session:
            set_calendar_scored(session, scored)
        self.backtest_version += 1
        self.bus.publish(Event("forecast.backtested", {"buckets": [r.bucket for r in reports]}))
        return reports

    def backtest_report(self, bucket: str) -> BacktestReport | None:
        with self.sm() as session:
            return latest_backtest(session, bucket)

    # ------------------------------------------------------------------ retention (ADR 0028)

    def prune_due(self) -> bool:
        """At daemon start, then once a day. Not stored: a prune with nothing to delete is cheap."""
        return self.last_prune_at is None or self.clock.now() - self.last_prune_at >= FORECAST_PRUNE_EVERY

    def prune_stored_forecasts(self) -> int:
        """Delete stored forecasts older than FORECAST_RETENTION. Returns the number of slot rows deleted."""
        now = self.clock.now()
        self.last_prune_at = now  # before the work, so that a failure is retried tomorrow, not every tick
        before = now - FORECAST_RETENTION
        with self.sm.begin() as session:
            fits, slots = prune_forecasts(session, before)
        log.info("forecast.pruned", before=before.isoformat(), fits=fits, slots=slots)
        return slots

    def activity(self, recent_jump: timedelta = RECENT_JUMP) -> Activity:
        """Is the user working right now? (plan §6.3)"""
        now = self.clock.now()
        start = now - recent_jump - timedelta(hours=1)
        with self.sm() as session:
            last_manual = last_manual_event_at(session)
            readings, raw = observation_inputs(session, FIVE_HOUR, start, now)
            fit = latest_cost_model(session, FIVE_HOUR)
        rises: list[ReadingRise] = []
        ordered = sorted((r for r in readings if r.resets_at is not None), key=lambda r: r.ts)
        for a, b in itertools.pairwise(ordered):
            assert a.resets_at is not None
            assert b.resets_at is not None
            if abs(a.resets_at - b.resets_at) > timedelta(minutes=5):
                continue  # a reset in between: the change says nothing about usage
            inside = [(m, t) for ts, m, t, _ in raw if a.ts < ts <= b.ts]
            explained = estimate_pct(fit, inside) if fit else None
            rises.append(ReadingRise(a.ts, b.ts, b.used_pct - a.used_pct, explained))
        return user_activity(now, last_manual, rises, recent_jump=recent_jump)

    # ------------------------------------------------------------------ queries

    def latest(self) -> list[LimitReading]:
        with self.sm() as session:
            return latest_readings(session)

    def resets_fresh(self) -> bool:
        with self.sm() as session:
            return reset_watcher.reset_times_fresh(latest_reset_reading(session), self.clock.now())

    def source_health(self) -> list[dict[str, object]]:
        now = self.clock.now()
        stale = timedelta(seconds=self.settings.stale_after_seconds)
        with self.sm() as session:
            rows = list(session.scalars(select(SourceStatusRow)))
        return [
            {
                "name": r.name,
                "last_ok_at": r.last_ok_at,
                "last_error_at": r.last_error_at,
                "last_error": r.last_error,
                "ok": r.last_ok_at is not None
                and now - r.last_ok_at <= stale
                and (r.last_error_at is None or r.last_error_at <= r.last_ok_at),
            }
            for r in rows
        ]

    def weekly_window(self) -> tuple[datetime, datetime] | None:
        """(start, reset) of the current weekly window, from the latest reported weekly reset."""
        for r in self.latest():
            if r.bucket == SEVEN_DAY and r.resets_at is not None:
                reset = reset_watcher.project_reset(r.resets_at, r.bucket, self.clock.now())
                return reset - timedelta(days=7), reset
        return None

    def _split_weigh(self, session: Session) -> Weigh:
        """Weighs tokens by the fitted cost model if it is trustworthy, else by price (ADR 0045)."""
        five, weekly = latest_cost_model(session, FIVE_HOUR), latest_cost_model(session, SEVEN_DAY)
        weigh, source = split_weights(five, weekly)
        if source is not self._split_source:
            self._split_source = source
            log.info(
                "split.weights",
                source=source.value,
                five_low_confidence=five.low_confidence if five else None,
                weekly_low_confidence=weekly.low_confidence if weekly else None,
            )
        return weigh

    def _weighted_events(self, session: Session, start: datetime, end: datetime) -> list[WeightedEvent]:
        weigh = self._split_weigh(session)
        stmt = select(
            UsageEventRow.ts,
            UsageEventRow.model,
            UsageEventRow.input_tok,
            UsageEventRow.output_tok,
            UsageEventRow.cache_create_tok,
            UsageEventRow.cache_read_tok,
            UsageEventRow.is_agent,
        ).where(UsageEventRow.ts >= start, UsageEventRow.ts < end)
        return [
            WeightedEvent(
                ts=ts,
                weight=weigh(model, TokenCounts(input=i, output=o, cache_create=cc, cache_read=cr)),
                is_agent=agent,
            )
            for ts, model, i, o, cc, cr, agent in session.execute(stmt)
        ]

    def _surface_history(
        self, session: Session, start: datetime, end: datetime | None = None
    ) -> tuple[list[SurfaceShare], list[SurfacePoint]]:
        stmt = select(SurfaceReadingRow).where(SurfaceReadingRow.ts >= start).order_by(SurfaceReadingRow.ts)
        if end is not None:
            stmt = stmt.where(SurfaceReadingRow.ts < end)
        rows = list(session.scalars(stmt))
        by_ts: dict[datetime, list[SurfaceReadingRow]] = {}
        for r in rows:
            by_ts.setdefault(r.ts, []).append(r)
        points = [
            SurfacePoint(ts, sum(r.pct_of_limit for r in group if r.key != "claude_code"))
            for ts, group in by_ts.items()
        ]
        latest: list[SurfaceShare] = []
        if by_ts:
            last = by_ts[max(by_ts)]
            latest = [
                SurfaceShare(key=r.key, display_name=r.display_name, pct_of_limit=r.pct_of_limit)
                for r in last
            ]
        return latest, points

    def week_split(self) -> Split | None:
        window = self.weekly_window()
        if window is None:
            return None
        start, _ = window
        with self.sm() as session:
            events = self._weighted_events(session, start, self.clock.now())
            latest, _ = self._surface_history(session, start)
        manual_wt = sum(e.weight for e in events if not e.is_agent)
        agent_wt = sum(e.weight for e in events if e.is_agent)
        return weekly_split(latest, manual_wt, agent_wt)

    def week_series(self, step: timedelta = timedelta(hours=1)) -> list[SeriesPoint]:
        window = self.weekly_window()
        if window is None:
            return []
        start, reset = window
        end = min(reset, self.clock.now() + step)
        with self.sm() as session:
            events = self._weighted_events(session, start, end)
            latest, points = self._surface_history(session, start)
        return _window_series(events, latest, points, start, end, step)

    def utilisation_history(self, count: int) -> list[tuple[WeekUse, Split | None]]:
        """How full each of the last `count` weeks got and who filled it, oldest first (ADR 0050).

        The split is None for a week without a surface breakdown: it was never measured.
        """
        now = self.clock.now()
        out: list[tuple[WeekUse, Split | None]] = []
        with self.sm() as session:
            weigh = self._split_weigh(session)
            for week in week_use(weekly_readings(session, recorded_since(now, count)), now, count):
                weight = {True: 0.0, False: 0.0}
                for model, agent, tokens in usage_totals(session, week.start, week.end):
                    weight[agent] += weigh(model, tokens)
                breakdown = fullest_breakdown(session, week.start, week.end)
                split = weekly_split(breakdown, manual_wt=weight[False], agent_wt=weight[True])
                out.append((week, scaled_split(split, week.used_pct)))
        return out

    def split_history(self) -> list[SeriesPoint]:
        """The hourly split of every recorded week, oldest first, for the data export (ADR 0042).

        Each week is in % of its own weekly limit, computed as `week_series` does. Weeks without a reported
        reset or without a surface breakdown are left out: their split was never measured.
        """
        step = timedelta(hours=1)
        now = self.clock.now()
        out: list[SeriesPoint] = []
        with self.sm() as session:
            for start, end in reset_watcher.weekly_windows(weekly_reset_reports(session)):
                events = self._weighted_events(session, start, end)
                latest, points = self._surface_history(session, start, end)
                if not points:
                    continue
                # Up to and including the current hour, or the last (maybe partial) hour of a past week.
                slots = (now - start) // step + 1 if now < end else -((start - end) // step)
                out.extend(_window_series(events, latest, points, start, start + slots * step, step))
        return out


def _window_series(
    events: list[WeightedEvent],
    latest: list[SurfaceShare],
    points: list[SurfacePoint],
    start: datetime,
    end: datetime,
    step: timedelta,
) -> list[SeriesPoint]:
    visible = sum(s.pct_of_limit for s in latest if s.key == "claude_code")
    # Invisible usage is cumulative from the window start, where it is 0 by definition.
    baseline = [SurfacePoint(start, 0.0)] if points else []
    return hourly_series(events, baseline + points, visible, start, end, step)
