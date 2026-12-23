"""Storage of forecast fits and backtest scores (plan §6.2, ADR 0028). An I/O adapter: no model logic."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Any, cast

from sqlalchemy import CursorResult, delete, func, select
from sqlalchemy.orm import Session

from surplus.db.models import ForecastBacktestRow, ForecastFitRow, ForecastRow
from surplus.predictor.backtest import BacktestReport, ModelScore
from surplus.predictor.baseline import SeasonalBaseline, SlotForecast

V1, V2 = "v1", "v2"


def save_forecast(session: Session, model: SeasonalBaseline, slots: Sequence[SlotForecast]) -> int:
    """Store one fit of the seasonal baseline with the slots it forecast. A second save of the same fit
    (same bucket and fit time) stores nothing. Returns the number of slot rows stored."""
    exists = session.scalar(
        select(ForecastFitRow.id).where(
            ForecastFitRow.bucket == model.bucket,
            ForecastFitRow.model == V1,
            ForecastFitRow.ts_fitted == model.fitted_at,
        )
    )
    if exists is not None:
        return 0
    fit = ForecastFitRow(
        bucket=model.bucket,
        model=V1,
        ts_fitted=model.fitted_at,
        history_days=model.history_days,
        cold_start=model.cold_start,
    )
    return _add_fit(session, fit, slots)


def save_contextual(
    session: Session,
    bucket: str,
    made_at: datetime,
    history_days: float,
    slots: Sequence[SlotForecast],
    every: timedelta,
) -> int:
    """Store a near-term forecast of v2 that the live plan used, unless one made less than `every` before
    `made_at` is stored already. `ts_fitted` is when the forecast was made, not when the booster was fitted:
    v2 forecasts anew from the latest usage on every plan. Returns the number of slot rows stored."""
    if not slots:
        return 0
    recent = session.scalar(
        select(ForecastFitRow.id)
        .where(
            ForecastFitRow.bucket == bucket,
            ForecastFitRow.model == V2,
            ForecastFitRow.ts_fitted > made_at - every,
            ForecastFitRow.ts_fitted <= made_at,
        )
        .limit(1)
    )
    if recent is not None:
        return 0
    fit = ForecastFitRow(
        bucket=bucket,
        model=V2,
        ts_fitted=made_at,
        history_days=history_days,
        cold_start=False,  # v2 is only live after winning a 4-week backtest (ADR 0029)
    )
    return _add_fit(session, fit, slots)


def _add_fit(session: Session, fit: ForecastFitRow, slots: Sequence[SlotForecast]) -> int:
    session.add(fit)
    session.flush()
    session.add_all(
        ForecastRow(
            fit_id=fit.id, slot_start=s.slot_start, p50_pct=s.p50_pct, p90_pct=s.p90_pct, basis=str(s.basis)
        )
        for s in slots
    )
    return len(slots)


def stored_forecasts(
    session: Session, bucket: str, start: datetime, end: datetime, model: str = V1
) -> dict[datetime, tuple[float, float]]:
    """{slot_start: (p50, p90)} for slots in `[start, end)`, each from the latest fit that forecast it."""
    stmt = (
        select(ForecastRow.slot_start, ForecastRow.p50_pct, ForecastRow.p90_pct)
        .join(ForecastFitRow, ForecastRow.fit_id == ForecastFitRow.id)
        .where(
            ForecastFitRow.bucket == bucket,
            ForecastFitRow.model == model,
            ForecastRow.slot_start >= start,
            ForecastRow.slot_start < end,
        )
        .order_by(ForecastFitRow.ts_fitted)
    )
    out: dict[datetime, tuple[float, float]] = {}
    for slot, p50, p90 in session.execute(stmt):
        out[slot] = (p50, p90)  # later fits overwrite earlier ones
    return out


def prune_forecasts(session: Session, before: datetime) -> tuple[int, int]:
    """Delete every fit made before `before`, with all its slots. Backtest scores are kept.
    Returns the number of (fits, slot rows) deleted."""
    old = select(ForecastFitRow.id).where(ForecastFitRow.ts_fitted < before)
    no_sync = {"synchronize_session": False}
    # The slots first, by hand, so that the count is known; the foreign key would cascade anyway.
    slots = session.execute(delete(ForecastRow).where(ForecastRow.fit_id.in_(old)), execution_options=no_sync)
    fits = session.execute(
        delete(ForecastFitRow).where(ForecastFitRow.ts_fitted < before), execution_options=no_sync
    )
    return cast(CursorResult[Any], fits).rowcount, cast(CursorResult[Any], slots).rowcount


def forecast_fit_count(session: Session, bucket: str, since: datetime) -> int:
    return int(
        session.scalar(
            select(func.count(ForecastFitRow.id)).where(
                ForecastFitRow.bucket == bucket, ForecastFitRow.ts_fitted >= since
            )
        )
        or 0
    )


def save_backtest(session: Session, report: BacktestReport) -> None:
    for s in report.scores:
        session.add(
            ForecastBacktestRow(
                bucket=report.bucket,
                ts_computed=report.computed_at,
                period_start=report.start,
                weeks=report.weeks,
                model=s.model,
                p50_loss=s.p50_loss,
                p90_loss=s.p90_loss,
                points=s.points,
                fits=s.fits,
                scored_start=report.scored_start,
                scored_end=report.scored_end,
            )
        )


def latest_backtest(session: Session, bucket: str) -> BacktestReport | None:
    ts = session.scalar(
        select(func.max(ForecastBacktestRow.ts_computed)).where(ForecastBacktestRow.bucket == bucket)
    )
    if ts is None:
        return None
    rows = list(
        session.scalars(
            select(ForecastBacktestRow)
            .where(ForecastBacktestRow.bucket == bucket, ForecastBacktestRow.ts_computed == ts)
            .order_by(ForecastBacktestRow.id)
        )
    )
    first = rows[0]
    return BacktestReport(
        bucket=bucket,
        computed_at=first.ts_computed,
        start=first.period_start,
        weeks=first.weeks,
        scores=tuple(ModelScore(r.model, r.p50_loss, r.p90_loss, r.points, r.fits) for r in rows),
        scored_start=first.scored_start,
        scored_end=first.scored_end,
    )


def latest_backtest_at(session: Session) -> datetime | None:
    return session.scalar(select(func.max(ForecastBacktestRow.ts_computed)))
