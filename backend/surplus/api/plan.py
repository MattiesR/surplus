"""The live plan for the dashboard timeline (plan §7.2): windows, allocations, reasons and the forecast."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

import structlog
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from surplus import preferences
from surplus.domain.events import Event
from surplus.domain.models import FIVE_HOUR, SEVEN_DAY
from surplus.planning import PlanService
from surplus.predictor.promotion import ForecastModel

router = APIRouter(prefix="/api", tags=["plan"])
log = structlog.get_logger(__name__)


class WindowOut(BaseModel):
    start: datetime
    end: datetime
    current: bool
    manual_p90: float  # pp of the 5-hour window predicted for the user
    capacity: float  # pp an agent could use
    allocation: float  # pp planned for agents
    reason: str
    open_share: float = Field(
        description="0-1: the part of the window in which quiet hours and holidays allow automatic runs"
    )


class WeeklyOut(BaseModel):
    free: float
    manual_future: float
    reserve: float
    surplus: float
    planned: float  # ppw the windows' allocations add up to
    reasons: list[str]


class ForecastOut(BaseModel):
    start: datetime
    p50: float
    p90: float
    basis: str


class NearTermOut(BaseModel):
    bucket: str
    preferred: str = Field(description="v1 or v2: the model the user chose")
    live: str = Field(description="v1 or v2: the model that forecasts this bucket's next 5 h in this plan")
    reasons: list[str]


class PlanOut(BaseModel):
    available: bool
    unavailable: str | None
    generated_at: datetime | None = None
    weekly_reset: datetime | None = None
    allowed_now: float = 0.0
    blocked_now: str | None = Field(
        default=None, description="'quiet hours' or 'holiday mode' while they block automatic runs"
    )
    confidence: float | None = None
    confidence_reasons: list[str] = []
    weekly_per_five: float | None = None
    conversion_source: str | None = None
    conversion_reason: str | None = None
    trend: float = 1.0
    user_active: bool = False
    drift_minutes: float | None = None
    weekly: WeeklyOut | None = None
    windows: list[WindowOut] = []
    forecast: list[ForecastOut] = []
    near_term: list[NearTermOut] = []


@router.get("/plan")
def get_plan(request: Request) -> PlanOut:
    svc: PlanService = request.app.state.planner
    live = svc.current()
    p = live.plan
    if p is None:
        return PlanOut(available=False, unavailable=live.unavailable)
    return PlanOut(
        available=True,
        unavailable=None,
        generated_at=p.generated_at,
        weekly_reset=p.weekly_reset,
        allowed_now=p.allowed_now,
        blocked_now=p.blocked_now,
        confidence=live.confidence.value if live.confidence else None,
        confidence_reasons=list(live.confidence.reasons) if live.confidence else [],
        weekly_per_five=p.weekly_per_five,
        conversion_source=live.conversion.source if live.conversion else None,
        conversion_reason=live.conversion.reason if live.conversion else None,
        trend=live.trend,
        user_active=live.user_active,
        drift_minutes=live.drift.total_seconds() / 60 if live.drift else None,
        weekly=WeeklyOut(
            free=p.weekly.free,
            manual_future=p.weekly.manual_future,
            reserve=p.weekly.reserve,
            surplus=p.weekly.surplus,
            planned=p.planned_weekly,
            reasons=list(p.weekly.reasons),
        ),
        windows=[
            WindowOut(
                start=w.start,
                end=w.end,
                current=w.current,
                manual_p90=w.manual_p90,
                capacity=w.capacity,
                allocation=w.allocation,
                reason=w.reason,
                open_share=w.open_share,
            )
            for w in p.windows
        ],
        forecast=[
            ForecastOut(start=f.slot_start, p50=f.p50_pct, p90=f.p90_pct, basis=str(f.basis))
            for f in live.forecast
        ],
        near_term=[
            NearTermOut(
                bucket=c.bucket, preferred=c.preferred.value, live=c.live.value, reasons=list(c.reasons)
            )
            for c in live.near_term
        ],
    )


# ---------------------------------------------------------------- the promotion path for v2 (ADR 0029)

PROMOTION_BUCKET = FIVE_HOUR  # its near-term forecast sets the agents' hard stops


class PromotionBacktestOut(BaseModel):
    computed_at: datetime
    window_start: datetime
    window_end: datetime
    points: int
    v1_loss: float
    v2_loss: float


class BucketVerdictOut(BaseModel):
    bucket: str
    eligible: bool = Field(description="v2 beats v1 on the backtest now, so it may forecast this bucket")
    reasons: list[str]
    backtest: PromotionBacktestOut | None


class ForecastModelOut(BaseModel):
    preferred: str = Field(description="v1 or v2: the near-term model the user chose")
    can_promote: bool = Field(description="v2 beats v1 on the 5-hour backtest, so it may be promoted now")
    buckets: list[BucketVerdictOut]


class ForecastModelIn(BaseModel):
    model: Literal["v1", "v2"]


def _forecast_model(request: Request) -> ForecastModelOut:
    svc: PlanService = request.app.state.planner
    with svc.sm() as session:
        preferred = preferences.forecast_model(session)
    buckets: list[BucketVerdictOut] = []
    for bucket in (FIVE_HOUR, SEVEN_DAY):
        score, verdict = svc.backtest(bucket)
        buckets.append(
            BucketVerdictOut(
                bucket=bucket,
                eligible=verdict.eligible,
                reasons=list(verdict.reasons),
                backtest=None
                if score is None
                else PromotionBacktestOut(
                    computed_at=score.computed_at,
                    window_start=score.window_start,
                    window_end=score.window_end,
                    points=score.points,
                    v1_loss=score.v1_loss,
                    v2_loss=score.v2_loss,
                ),
            )
        )
    can = next(b.eligible for b in buckets if b.bucket == PROMOTION_BUCKET)
    return ForecastModelOut(preferred=preferred.value, can_promote=can, buckets=buckets)


@router.get("/forecast/model")
def get_forecast_model(request: Request) -> ForecastModelOut:
    """The near-term forecast model: the user's choice and the backtest verdict per bucket."""
    return _forecast_model(request)


@router.put("/forecast/model")
def put_forecast_model(request: Request, body: ForecastModelIn) -> ForecastModelOut:
    """Promote v2 by hand (only while it beats v1 on the 5-hour backtest), or go back to v1 (always)."""
    svc: PlanService = request.app.state.planner
    model = ForecastModel(body.model)
    svc.backtests.clear()  # a change by hand is checked against, and then shows, a freshly fetched backtest
    if model is ForecastModel.V2:
        verdict = svc.verdict(PROMOTION_BUCKET)
        if not verdict.eligible:
            log.info("forecast.promotion_refused", reasons=list(verdict.reasons))
            raise HTTPException(409, "v2 cannot be promoted: " + "; ".join(verdict.reasons))
    with svc.sm.begin() as session:
        preferences.set_forecast_model(session, model)
    log.info("forecast.model", model=model.value)
    request.app.state.collector.bus.publish(Event("limits.updated", {"source": "forecast_model"}))
    return _forecast_model(request)
