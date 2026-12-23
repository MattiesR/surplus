"""The automated backtest report (plan §6.2, ADR 0028): v1 against v2, pinball loss over the last 4 weeks."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta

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
from surplus.domain.models import FIVE_HOUR
from surplus.planning import PlanService
from surplus.predictor.backtest import MIN_POINTS, V1, V1_STORED, V2, V2_CALENDAR, V2_STORED
from surplus.predictor.promotion import ForecastModel

router = APIRouter(prefix="/api/forecast", tags=["forecast"])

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
    """The optional calendar behind `v2_calendar` (ADR 0047). Never its URL or anything that is in it."""

    configured: bool
    usable: bool = Field(description="its busy times are known and recent enough for v2")
    read_at: datetime | None = Field(description="the last successful read")
    error: str | None = Field(description="why the last try failed")


class BacktestOut(BaseModel):
    reports: list[BucketBacktestOut]
    # v1, v2 or v2_calendar: what the plan uses for the next 5 h of the 5-hour bucket (ADR 0029, 0031, 0047)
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
