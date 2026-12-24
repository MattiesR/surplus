"""The automated backtest report (plan §6.2, ADR 0028): v1 against v2, pinball loss over the last 4 weeks. And
what the user tells v2 about their days: days off and calendar busy times (ADR 0049)."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import date, datetime, timedelta

import structlog
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from surplus import preferences
from surplus.collector.service import (
    BACKTEST_BUCKETS,
    BACKTEST_EVERY,
    BACKTEST_MANUAL_COOLDOWN,
    BacktestBusyError,
    BacktestCooldownError,
    Collector,
)
from surplus.collector.sources import calendar as calendar_source
from surplus.domain.events import Event
from surplus.domain.models import FIVE_HOUR
from surplus.planning import PlanService
from surplus.predictor.backtest import MIN_POINTS, V1, V1_STORED, V2, V2_CALENDAR, V2_STORED
from surplus.predictor.context import day_ranges, days_in, merge_spans, without
from surplus.predictor.promotion import ForecastModel
from surplus.secrets import ICS_URL, has_secret, read_secret

router = APIRouter(prefix="/api/forecast", tags=["forecast"])
log = structlog.get_logger(__name__)

DESCRIPTIONS = {
    V1: "Seasonal baseline, refitted daily in the backtest",
    V2: "Contextual gradient-boosted model, refitted weekly in the backtest",
    V2_CALENDAR: "v2 that also knows when your calendar is busy; it replaces v2 only while it does better",
    V1_STORED: "The v1 forecasts Surplus actually made and stored",
    V2_STORED: "The v2 forecasts Surplus actually made and stored, only from when v2 was live",
}


class ScoreOut(BaseModel):
    model: str
    description: str
    p50_loss: float | None  # mean pinball loss at q=0.5, pp of the bucket
    p90_loss: float | None
    score: float | None  # p50_loss + p90_loss; lower is better
    points: int
    fits: int


class BucketBacktestOut(BaseModel):
    bucket: str
    computed_at: datetime
    period_start: datetime
    weeks: int
    v2_better: bool
    scores: list[ScoreOut]


class CalendarOut(BaseModel):
    """The optional calendar behind `v2_calendar` (ADR 0048). Never its URL or anything that is in it."""

    configured: bool
    usable: bool = Field(description="its busy times are known and recent enough for v2")
    read_at: datetime | None = Field(description="the last successful read")
    error: str | None = Field(description="why the last try failed")


class BacktestOut(BaseModel):
    reports: list[BucketBacktestOut]
    # v1, v2 or v2_calendar: what the plan uses for the next 5 h of the 5-hour bucket (ADR 0029, 0031, 0048)
    live_model: str
    min_points: int
    refresh_hours: float
    next_run_at: datetime | None
    running: bool = Field(description="a backtest is computing right now")
    run_now_at: datetime | None = Field(
        description="when 'Run now' is allowed again (a few minutes after the last backtest); null = now"
    )
    cooldown_minutes: float
    calendar: CalendarOut


@router.get("/backtest")
def get_backtest(request: Request) -> BacktestOut:
    return _report(request)


@router.post("/backtest/run", responses={409: {"description": "running"}, 429: {"description": "too soon"}})
async def run_backtest(request: Request) -> BacktestOut:
    """Run the daily backtest now (plan §6.2). CPU only, no quota; one at a time, a few minutes apart."""
    collector: Collector = request.app.state.collector
    try:
        await asyncio.to_thread(collector.run_backtests_now)
    except BacktestBusyError as exc:
        raise HTTPException(409, "A backtest is already running.") from exc
    except BacktestCooldownError as exc:
        retry = max(1, int((exc.ready_at - collector.clock.now()).total_seconds()))
        raise HTTPException(
            429,
            f"The last backtest is less than {_minutes(BACKTEST_MANUAL_COOLDOWN)} minutes old.",
            headers={"Retry-After": str(retry)},
        ) from exc
    return await asyncio.to_thread(_report, request)


def _minutes(delta: timedelta) -> int:
    return int(delta.total_seconds() // 60)


def _calendar(collector: Collector) -> CalendarOut:
    feed = collector.calendar
    if feed is None:
        return CalendarOut(configured=False, usable=False, read_at=None, error=None)
    state = feed.state
    return CalendarOut(
        configured=state.fingerprint is not None,
        usable=feed.current() is not None,
        read_at=state.read_at,
        error=state.error,
    )


def _report(request: Request) -> BacktestOut:
    collector: Collector = request.app.state.collector
    reports: list[BucketBacktestOut] = []
    for bucket in BACKTEST_BUCKETS:
        r = collector.backtest_report(bucket)
        if r is None:
            continue
        reports.append(
            BucketBacktestOut(
                bucket=r.bucket,
                computed_at=r.computed_at,
                period_start=r.start,
                weeks=r.weeks,
                v2_better=r.v2_better,
                scores=[
                    ScoreOut(
                        model=s.model,
                        description=DESCRIPTIONS.get(s.model, s.model),
                        p50_loss=s.p50_loss,
                        p90_loss=s.p90_loss,
                        score=s.score,
                        points=s.points,
                        fits=s.fits,
                    )
                    for s in r.scores
                ],
            )
        )
    last = max((r.computed_at for r in reports), default=collector.last_backtest_at)
    planner: PlanService = request.app.state.planner
    with planner.sm() as session:
        preferred = preferences.forecast_model(session)
    live = V1
    if preferred is ForecastModel.V2 and planner.verdict(FIVE_HOUR).eligible:
        five = collector.backtest_report(FIVE_HOUR)
        live = five.v2_variant(calendar=collector.scored_calendar() is not None) if five else V2
    return BacktestOut(
        reports=reports,
        live_model=live,
        min_points=MIN_POINTS,
        refresh_hours=BACKTEST_EVERY.total_seconds() / 3600,
        next_run_at=None if last is None else last + BACKTEST_EVERY,
        running=collector.backtest_running,
        run_now_at=collector.backtest_ready_at(),
        cooldown_minutes=BACKTEST_MANUAL_COOLDOWN.total_seconds() / 60,
        calendar=_calendar(collector),
    )


# ------------------------------------------------------------------- days off and calendar (ADR 0049)

WEEK = timedelta(days=7)


class DayRangeModel(BaseModel):
    first_day: date = Field(description="local date, included")
    last_day: date = Field(description="local date, included")


class OnDemandCalendarOut(BaseModel):
    """The calendar that is fetched only when the user asks. `CalendarOut` is the hourly one (ADR 0048)."""

    configured: bool = Field(description="a calendar link is stored; the link itself is never returned")
    fetched_at: datetime | None = Field(description="when you last fetched it; it never updates by itself")
    covers_until: datetime | None = Field(description="busy times are known up to here")
    busy_hours_next_week: float | None = Field(description="busy hours in the coming 7 days")


class ForecastContextOut(BaseModel):
    days_off: list[DayRangeModel]
    calendar: OnDemandCalendarOut
    timezone: str


@router.get("/context")
def get_context(request: Request) -> ForecastContextOut:
    """What v2 knows about your days: days off and on-demand calendar busy times."""
    collector: Collector = request.app.state.collector
    now, tz = collector.clock.now(), collector.settings.tz()
    with collector.sm() as session:
        days = preferences.get_days_off(session)
        cal = preferences.get_calendar(session)
    ahead = merge_spans(cal.spans, now, now + WEEK) if cal else ()
    hours = sum((s.end - s.start) / timedelta(hours=1) for s in ahead)
    return ForecastContextOut(
        days_off=[DayRangeModel(first_day=r.first, last_day=r.last) for r in day_ranges(days)],
        calendar=OnDemandCalendarOut(
            configured=has_secret(collector.paths.secrets_file, ICS_URL),
            fetched_at=cal.fetched_at if cal else None,
            covers_until=cal.end if cal else None,
            busy_hours_next_week=round(hours, 1) if cal else None,
        ),
        timezone=str(getattr(tz, "key", tz)),
    )


@router.post("/days-off")
def add_days_off(request: Request, body: DayRangeModel) -> ForecastContextOut:
    """Tell v2 about days off, past or coming. They do not start or stop agents: that is holiday mode."""
    return _change_days_off(request, lambda days: days | days_in(body.first_day, body.last_day))


@router.delete("/days-off")
def remove_days_off(request: Request, first_day: date, last_day: date) -> ForecastContextOut:
    return _change_days_off(request, lambda days: without(days, first_day, last_day))


def _change_days_off(
    request: Request, change: Callable[[frozenset[date]], frozenset[date]]
) -> ForecastContextOut:
    collector: Collector = request.app.state.collector
    try:
        with collector.sm.begin() as session:
            days = preferences.set_days_off(session, change(preferences.get_days_off(session)))
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    log.info("preferences.days_off", days=len(days))
    collector.bus.publish(Event("limits.updated", {"source": "preferences"}))
    return get_context(request)


@router.post(
    "/calendar/refresh",
    responses={409: {"description": "no calendar link stored"}, 502: {"description": "the fetch failed"}},
)
def refresh_calendar(request: Request) -> ForecastContextOut:
    """Fetch your calendar now and keep only its busy times. Surplus never fetches it by itself. After a
    failed fetch the busy times of the last one stay."""
    collector: Collector = request.app.state.collector
    url = read_secret(collector.paths.secrets_file, ICS_URL)
    if url is None:
        raise HTTPException(409, "No calendar link stored: run `surplus calendar url --on-demand` first.")
    try:
        cal = calendar_source.fetch(url, collector.clock.now(), collector.settings.tz())
    except calendar_source.CalendarError as exc:
        log.warning("calendar.fetch_failed", error=str(exc))
        raise HTTPException(502, f"Not refreshed: {exc}.") from None
    with collector.sm.begin() as session:
        preferences.set_calendar(session, cal)
    log.info("calendar.fetched", spans=len(cal.spans))
    collector.bus.publish(Event("limits.updated", {"source": "preferences"}))
    return get_context(request)
