"""The fitted cost model (plan §5.3, ADR 0009) for the dashboard: coefficients, R², the low-confidence flag,
the windows left out for invisible usage, the fit's reasons and when it was last fitted. Read-only; the
collector refits it on its own schedule."""

from __future__ import annotations

import itertools
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, Field

from surplus.collector.service import COST_MODEL_REFIT_EVERY, Collector
from surplus.domain.models import FIVE_HOUR, SEVEN_DAY
from surplus.predictor.cost_model import FAMILIES, MIN_WINDOWS, R2_THRESHOLD, CostModelFit, dropped_windows

DEFAULT_HISTORY_DAYS = 90
MAX_HISTORY_DAYS = 365

router = APIRouter(prefix="/api", tags=["cost-model"])


class CoefficientOut(BaseModel):
    family: str
    pct_per_weighted_token: float = Field(description="% of the bucket's limit per input-token equivalent")
    source: str = Field(description="fit: fitted from this bucket's windows · prior: price-ratio prior")
    n_windows: int = Field(description="windows in which this family spent tokens")


class CostModelFitOut(BaseModel):
    bucket: str
    fitted_at: datetime
    r2: float | None
    n_windows: int = Field(description="windows the fit used (after any were left out)")
    dropped_windows: int = Field(description="windows left out for invisible usage (weekly fits, ADR 0027)")
    low_confidence: bool = Field(description="True → callers widen their margins or fall back to the prior")
    reasons: list[str]
    weights: dict[str, float] = Field(description="fixed token-kind weights (input = 1)")
    coefficients: list[CoefficientOut]


class CostModelOut(BaseModel):
    r2_threshold: float
    min_windows: int
    refit_every_hours: float
    last_fit_at: datetime | None = Field(description="newest refit attempt, even one that stored nothing")
    next_fit_at: datetime | None
    fits: list[CostModelFitOut]


class BucketHistoryOut(BaseModel):
    bucket: str
    fits: list[CostModelFitOut] = Field(description="oldest first; at most one per nightly refit")


class CostModelHistoryOut(BaseModel):
    days: int
    r2_threshold: float
    buckets: list[BucketHistoryOut]


def _bucket_order(bucket: str) -> tuple[int, str]:
    return ({FIVE_HOUR: 0, SEVEN_DAY: 1}.get(bucket, 2), bucket)


def _family_order(family: str) -> int:
    return FAMILIES.index(family) if family in FAMILIES else len(FAMILIES)


def fit_out(fit: CostModelFit) -> CostModelFitOut:
    return CostModelFitOut(
        bucket=fit.bucket,
        fitted_at=fit.fitted_at,
        r2=fit.r2,
        n_windows=fit.n_windows,
        dropped_windows=dropped_windows(fit.reasons),
        low_confidence=fit.low_confidence,
        reasons=list(fit.reasons),
        weights=fit.weights.as_dict(),
        coefficients=[
            CoefficientOut(
                family=c.family,
                pct_per_weighted_token=c.pct_per_weighted_token,
                source=c.source.value,
                n_windows=c.n_windows,
            )
            for c in sorted(fit.coefficients.values(), key=lambda c: _family_order(c.family))
        ],
    )


@router.get("/cost-model")
def get_cost_model(request: Request) -> CostModelOut:
    collector: Collector = request.app.state.collector
    last = collector.last_cost_fit_attempt()
    return CostModelOut(
        r2_threshold=R2_THRESHOLD,
        min_windows=MIN_WINDOWS,
        refit_every_hours=COST_MODEL_REFIT_EVERY.total_seconds() / 3600,
        last_fit_at=last,
        next_fit_at=None if last is None else last + COST_MODEL_REFIT_EVERY,
        fits=[fit_out(f) for f in sorted(collector.cost_models(), key=lambda f: _bucket_order(f.bucket))],
    )


@router.get("/cost-model/history")
def get_cost_model_history(
    request: Request, days: Annotated[int, Query(ge=1, le=MAX_HISTORY_DAYS)] = DEFAULT_HISTORY_DAYS
) -> CostModelHistoryOut:
    """How R², the low-confidence flag and the coefficients moved from refit to refit, per bucket."""
    collector: Collector = request.app.state.collector
    grouped = itertools.groupby(collector.cost_model_history(days), key=lambda f: f.bucket)
    buckets = [BucketHistoryOut(bucket=b, fits=[fit_out(f) for f in fits]) for b, fits in grouped]
    return CostModelHistoryOut(
        days=days,
        r2_threshold=R2_THRESHOLD,
        buckets=sorted(buckets, key=lambda b: _bucket_order(b.bucket)),
    )
