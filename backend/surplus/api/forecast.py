"""The automated backtest report (plan §6.2, ADR 0028): v1 against v2, pinball loss over the last 4 weeks."""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Request
from pydantic import BaseModel

from surplus import preferences
from surplus.collector.service import BACKTEST_BUCKETS, BACKTEST_EVERY, Collector
from surplus.domain.models import FIVE_HOUR
from surplus.planning import PlanService
from surplus.predictor.backtest import MIN_POINTS, V1, V1_STORED, V2
from surplus.predictor.promotion import ForecastModel

router = APIRouter(prefix="/api/forecast", tags=["forecast"])

DESCRIPTIONS = {
    V1: "Seasonal baseline, refitted daily in the backtest",
    V2: "Contextual gradient-boosted model, refitted weekly in the backtest",
    V1_STORED: "The forecasts Surplus actually made and stored",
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


class BacktestOut(BaseModel):
    reports: list[BucketBacktestOut]
    live_model: str  # the model the plan uses for the next 5 h of the 5-hour bucket (ADR 0029, 0030)
    min_points: int
    refresh_hours: float
    next_run_at: datetime | None


@router.get("/backtest")
def get_backtest(request: Request) -> BacktestOut:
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
    live = V2 if preferred is ForecastModel.V2 and planner.verdict(FIVE_HOUR).eligible else V1
    return BacktestOut(
        reports=reports,
        live_model=live,
        min_points=MIN_POINTS,
        refresh_hours=BACKTEST_EVERY.total_seconds() / 3600,
        next_run_at=None if last is None else last + BACKTEST_EVERY,
    )
