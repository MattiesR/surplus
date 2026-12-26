"""Stored forecasts per fit, the daily backtest job and GET /api/forecast/backtest (ADR 0028)."""

from __future__ import annotations

import asyncio
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from surplus.api.app import create_app
from surplus.api.auth import load_or_create_token
from surplus.clock import FakeClock
from surplus.collector.forecast_store import latest_backtest, stored_forecasts
from surplus.collector.service import (
    BACKTEST_EVERY,
    BACKTEST_MANUAL_COOLDOWN,
    FORECAST_RETENTION,
    FORECAST_STORE_HORIZON,
    BacktestBusyError,
    BacktestCooldownError,
    Collector,
)
from surplus.config import Paths, Settings
from surplus.db.models import ForecastFitRow, ForecastRow
from surplus.domain.events import EventBus
from surplus.domain.models import FIVE_HOUR, SEVEN_DAY
from surplus.predictor.backtest import BACKTEST_WEEKS, V1, V1_STORED, V2, V2_STORED
from surplus.predictor.baseline import SLOT, SlotBasis, SlotForecast, SlotObservation
from surplus.predictor.contextual import BoostConfig
from surplus.predictor.promotion import MAX_BACKTEST_AGE

from conftest import T0

FAST = BoostConfig(n_trees=10)


def _obs(start: object, end: object) -> list[SlotObservation]:
    out: list[SlotObservation] = []
    t = start
    while t < end:  # type: ignore[operator]
        out.append(SlotObservation(t, 1.0 if 9 <= t.hour < 18 else 0.0))  # type: ignore[attr-defined]
        t += SLOT  # type: ignore[operator]
    return out


@pytest.fixture
def collector(
    sm: sessionmaker[Session], paths: Paths, clock: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> Collector:
    c = Collector(sm, paths, Settings(), clock, EventBus())
    history = _obs(T0 - timedelta(weeks=6), T0 + timedelta(days=2))

    def observations(bucket: str, history_len: timedelta = timedelta(weeks=8)) -> list[SlotObservation]:
        now = clock.now()
        return [o for o in history if now - history_len <= o.slot_start and o.slot_start + SLOT <= now]

    monkeypatch.setattr(c, "user_observations", observations)
    c.backtest_boost = FAST
    return c


def test_every_fit_stores_the_next_five_hours(
    collector: Collector, sm: sessionmaker[Session], clock: FakeClock
) -> None:
    model = collector.forecast_model(FIVE_HOUR)
    collector.forecast_model(FIVE_HOUR)  # cached: no new fit
    with sm() as s:
        assert s.scalar(select(func.count(ForecastFitRow.id))) == 1
        rows = list(s.scalars(select(ForecastRow).order_by(ForecastRow.slot_start)))
    assert len(rows) == 20 and rows[0].slot_start == T0
    assert rows[0].p90_pct == model.slot(T0).p90_pct and rows[0].basis == str(model.slot(T0).basis)

    clock.advance(timedelta(hours=1))
    collector.forecast_model(FIVE_HOUR)
    with sm() as s:
        assert s.scalar(select(func.count(ForecastFitRow.id))) == 2
        latest = stored_forecasts(s, FIVE_HOUR, T0, T0 + timedelta(hours=6))
    # Overlapping slots come from the latest fit; the first hour only from the first.
    assert min(latest) == T0 and max(latest) == T0 + timedelta(hours=6) - SLOT
    assert len(latest) == 24


def test_backtest_job_stores_and_reports(
    collector: Collector, sm: sessionmaker[Session], clock: FakeClock
) -> None:
    assert collector.backtest_due()
    collector.forecast_model(FIVE_HOUR)  # one stored forecast to score later
    clock.advance(timedelta(hours=6))
    reports = collector.run_backtests()
    assert [r.bucket for r in reports] == [FIVE_HOUR, SEVEN_DAY]
    assert not collector.backtest_due()
    stored = collector.backtest_report(FIVE_HOUR)
    assert stored is not None and [s.model for s in stored.scores] == [V1, V2, V1_STORED]
    live = stored.score(V1_STORED)
    assert live is not None and live.points == 20
    v1 = stored.score(V1)
    assert v1 is not None and v1.points > 0 and v1.p90_loss is not None
    clock.advance(BACKTEST_EVERY - timedelta(minutes=1))
    assert not collector.backtest_due()
    clock.advance(timedelta(minutes=1))
    assert collector.backtest_due()
    assert (
        timedelta(minutes=30) <= MAX_BACKTEST_AGE - BACKTEST_EVERY
    )  # the old score counts until the new one
    with sm() as s:
        assert latest_backtest(s, "unknown") is None


def test_v2_forecasts_stay_apart_from_v1_and_are_pruned_too(
    collector: Collector, sm: sessionmaker[Session], clock: FakeClock
) -> None:
    v1 = collector.forecast_model(FIVE_HOUR).forecast(T0, T0 + FORECAST_STORE_HORIZON)
    v2 = [SlotForecast(f.slot_start, FIVE_HOUR, 40.0, 50.0, SlotBasis.CONTEXTUAL) for f in v1]
    assert collector.store_contextual_forecast(FIVE_HOUR, []) == 0
    assert collector.store_contextual_forecast(FIVE_HOUR, v2) == 20
    assert collector.store_contextual_forecast(FIVE_HOUR, v2) == 0  # the same hour
    end = T0 + FORECAST_STORE_HORIZON
    with sm() as s:
        assert stored_forecasts(s, FIVE_HOUR, T0, end) == {f.slot_start: (f.p50_pct, f.p90_pct) for f in v1}
        assert set(stored_forecasts(s, FIVE_HOUR, T0, end, model=V2).values()) == {(40.0, 50.0)}
        assert stored_forecasts(s, SEVEN_DAY, T0, end, model=V2) == {}

    clock.advance(timedelta(hours=6))
    collector.run_backtests()
    report = collector.backtest_report(FIVE_HOUR)
    score = report.score(V1_STORED) if report else None
    assert score is not None and score.points == 20
    assert score.p50_loss is not None and score.p50_loss < 1.0  # v2's 40% would lose about 20
    live = report.score(V2_STORED) if report else None
    assert live is not None and live.points == 20 and live.fits == 0
    assert live.p50_loss is not None and live.p50_loss > 19.0
    weekly = collector.backtest_report(SEVEN_DAY)  # v2 was never live there: no row
    assert weekly is not None and weekly.score(V2_STORED) is None

    clock.advance(FORECAST_RETENTION)
    assert collector.prune_stored_forecasts() == 40
    assert _counts(sm) == (0, 0)


def test_backtest_endpoint(paths: Paths, clock: FakeClock, monkeypatch: pytest.MonkeyPatch) -> None:
    app = create_app(paths, Settings(), clock, background=False)
    with TestClient(app, base_url="http://127.0.0.1:8765") as c:
        h = {"Authorization": f"Bearer {load_or_create_token(paths.api_token_file)}"}
        empty = c.get("/api/forecast/backtest", headers=h).json()
        assert empty["reports"] == [] and empty["live_model"] == "v1" and empty["next_run_at"] is None
        collector: Collector = app.state.collector
        history = _obs(T0 - timedelta(weeks=5), T0)
        monkeypatch.setattr(collector, "user_observations", lambda bucket: history)
        collector.backtest_boost = FAST
        collector.run_backtests()
        body = c.get("/api/forecast/backtest", headers=h).json()
        # v2 goes live for a while: its stored forecasts get their own row.
        used = [
            SlotForecast(T0 + i * SLOT, FIVE_HOUR, 1.0, 2.0, SlotBasis.CONTEXTUAL)
            for i in range(FORECAST_STORE_HORIZON // SLOT)
        ]
        assert collector.store_contextual_forecast(FIVE_HOUR, used) == 20
        clock.advance(timedelta(hours=2))
        history.extend(_obs(T0, T0 + timedelta(hours=2)))
        collector.run_backtests()
        later = c.get("/api/forecast/backtest", headers=h).json()
    stored_v2 = later["reports"][0]["scores"][-1]
    assert stored_v2["model"] == "v2_stored" and stored_v2["points"] == 8  # completed slots only
    assert "live" in stored_v2["description"] and stored_v2["score"] is not None
    five = body["reports"][0]
    assert five["bucket"] == FIVE_HOUR and five["weeks"] == 4
    assert [s["model"] for s in five["scores"]] == ["v1", "v2", "v1_stored"]
    v1 = five["scores"][0]
    assert v1["score"] == pytest.approx(v1["p50_loss"] + v1["p90_loss"]) and v1["description"]
    assert body["next_run_at"] is not None and body["refresh_hours"] == 23


def test_backtest_by_hand_waits_for_the_cooldown_and_never_overlaps(
    collector: Collector, clock: FakeClock
) -> None:
    assert collector.backtest_ready_at() is None and not collector.backtest_running
    assert [r.bucket for r in collector.run_backtests_now()] == [FIVE_HOUR, SEVEN_DAY]
    assert collector.backtest_ready_at() == clock.now() + BACKTEST_MANUAL_COOLDOWN
    with pytest.raises(BacktestCooldownError) as cooldown:
        collector.run_backtests_now()
    assert cooldown.value.ready_at == clock.now() + BACKTEST_MANUAL_COOLDOWN
    clock.advance(BACKTEST_MANUAL_COOLDOWN)
    assert collector.backtest_ready_at() is None

    collector._backtest_lock.acquire()  # the daily job is computing
    try:
        assert collector.backtest_running
        with pytest.raises(BacktestBusyError):
            collector.run_backtests_now()
        with pytest.raises(BacktestBusyError):
            collector.run_backtests()
    finally:
        collector._backtest_lock.release()
    assert not collector.backtest_running
    assert len(collector.run_backtests_now()) == 2


def test_run_backtest_endpoint(paths: Paths, clock: FakeClock, monkeypatch: pytest.MonkeyPatch) -> None:
    app = create_app(paths, Settings(), clock, background=False)
    with TestClient(app, base_url="http://127.0.0.1:8765") as c:
        h = {"Authorization": f"Bearer {load_or_create_token(paths.api_token_file)}"}
        collector: Collector = app.state.collector
        history = _obs(T0 - timedelta(weeks=5), T0)
        monkeypatch.setattr(collector, "user_observations", lambda bucket: history)
        collector.backtest_boost = FAST
        before = c.get("/api/forecast/backtest", headers=h).json()
        assert before["running"] is False and before["run_now_at"] is None and before["cooldown_minutes"] == 5

        ran = c.post("/api/forecast/backtest/run", headers=h)
        assert ran.status_code == 200, ran.text
        body = ran.json()
        assert [r["bucket"] for r in body["reports"]] == [FIVE_HOUR, SEVEN_DAY]
        assert body["running"] is False and body["run_now_at"] is not None

        again = c.post("/api/forecast/backtest/run", headers=h)
        assert again.status_code == 429 and again.headers["retry-after"] == "300"
        assert "minutes old" in again.json()["detail"]

        clock.advance(BACKTEST_MANUAL_COOLDOWN)
        collector._backtest_lock.acquire()
        try:
            busy = c.post("/api/forecast/backtest/run", headers=h)
            assert busy.status_code == 409
            assert c.get("/api/forecast/backtest", headers=h).json()["running"] is True
        finally:
            collector._backtest_lock.release()
        assert c.post("/api/forecast/backtest/run", headers=h).status_code == 200


def _counts(sm: sessionmaker[Session]) -> tuple[int, int]:
    with sm() as s:
        fits = s.scalar(select(func.count(ForecastFitRow.id))) or 0
        return fits, s.scalar(select(func.count(ForecastRow.id))) or 0


def test_prune_deletes_whole_fits_past_the_retention(
    collector: Collector, sm: sessionmaker[Session], clock: FakeClock
) -> None:
    collector.forecast_model(FIVE_HOUR)
    collector.forecast_model(SEVEN_DAY)
    clock.advance(timedelta(hours=1))
    collector.forecast_model(FIVE_HOUR)
    assert _counts(sm) == (3, 60)

    clock.advance(FORECAST_RETENTION - timedelta(hours=1))  # the first two are exactly at the limit: kept
    assert collector.prune_stored_forecasts() == 0
    assert _counts(sm) == (3, 60)

    clock.advance(timedelta(minutes=1))
    assert collector.prune_stored_forecasts() == 40  # both buckets; the later fit keeps all its slots
    assert _counts(sm) == (1, 20)
    with sm() as s:
        kept = s.scalars(select(ForecastFitRow)).one()
        assert kept.ts_fitted == T0 + timedelta(hours=1)
        assert set(s.scalars(select(ForecastRow.fit_id))) == {kept.id}


def test_prune_never_changes_the_backtest(
    collector: Collector, sm: sessionmaker[Session], clock: FakeClock
) -> None:
    """The retention covers every slot the backtest reads, and the scores themselves are kept."""
    window = timedelta(weeks=BACKTEST_WEEKS)
    assert window + FORECAST_STORE_HORIZON < FORECAST_RETENTION
    collector.forecast_model(FIVE_HOUR)
    collector.run_backtests()
    before = collector.backtest_report(FIVE_HOUR)
    clock.advance(window)
    with sm() as s:
        read = stored_forecasts(s, FIVE_HOUR, clock.now() - window, clock.now())
    assert len(read) == 20
    collector.prune_stored_forecasts()
    with sm() as s:
        assert stored_forecasts(s, FIVE_HOUR, clock.now() - window, clock.now()) == read
    clock.advance(FORECAST_RETENTION)
    assert collector.prune_stored_forecasts() == 20
    assert before is not None and collector.backtest_report(FIVE_HOUR) == before


def test_prune_is_due_at_start_then_daily(collector: Collector, clock: FakeClock) -> None:
    assert collector.prune_due()
    collector.prune_stored_forecasts()
    assert not collector.prune_due()
    clock.advance(timedelta(hours=23, minutes=59))
    assert not collector.prune_due()
    clock.advance(timedelta(minutes=1))
    assert collector.prune_due()


async def test_the_collector_loop_prunes_even_after_a_failed_backtest(
    collector: Collector, sm: sessionmaker[Session], clock: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    collector.forecast_model(FIVE_HOUR)
    clock.advance(FORECAST_RETENTION + timedelta(days=1))
    attempts: list[int] = []

    async def no_probe() -> None:
        collector.last_probe_at = clock.now()

    def failing_backtest() -> None:
        attempts.append(1)
        collector.last_backtest_at = clock.now()
        raise RuntimeError("backtest failed")

    monkeypatch.setattr(collector, "probe_once", no_probe)
    monkeypatch.setattr(collector, "run_backtests", failing_backtest)
    monkeypatch.setattr(collector, "settings", Settings(tick_seconds=0))
    task = asyncio.create_task(collector.run_forever())
    try:
        async with asyncio.timeout(10):
            while collector.last_prune_at is None or _counts(sm)[0]:
                await asyncio.sleep(0.01)
    finally:
        task.cancel()
    assert attempts == [1] and _counts(sm) == (0, 0)
