"""r14's v2 model behind the promotion path (ADR 0031): backtest coverage, the gate's score, the live forecast,
the collector adapter, and the app wiring."""

from __future__ import annotations

import random
from datetime import date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from surplus import preferences
from surplus.api.app import create_app
from surplus.api.auth import load_or_create_token
from surplus.clock import FakeClock
from surplus.collector.contextual import CollectorContextual
from surplus.collector.forecast_store import stored_forecasts
from surplus.collector.service import Collector
from surplus.collector.store import insert_readings
from surplus.config import Paths, Settings
from surplus.domain.events import EventBus
from surplus.domain.models import FIVE_HOUR, SEVEN_DAY, LimitReading, ReadingSource
from surplus.planning import PlanService
from surplus.predictor.backtest import V1, V2, BacktestReport, ModelScore, backtest
from surplus.predictor.baseline import SLOT, SlotBasis, SlotObservation
from surplus.predictor.contextual import BoostConfig, UsageSeries, fit_contextual, forecast_slots
from surplus.predictor.promotion import ForecastModel, evaluate, score_from_report

from conftest import T0

FAST = BoostConfig(n_trees=20)


def _history(start: datetime, end: datetime, seed: int = 3) -> list[SlotObservation]:
    """Whole days off at random; whether today is a work day shows in the morning (v2 can learn it)."""
    rng = random.Random(seed)
    worked: dict[date, bool] = {}
    out: list[SlotObservation] = []
    t = start
    while t < end:
        on = worked.setdefault(t.date(), rng.random() < 0.5)
        out.append(SlotObservation(t, 1.0 if on and 9 <= t.hour < 18 else 0.0))
        t += SLOT
    return out


def _readings(sm: sessionmaker[Session], clock: FakeClock) -> None:
    t = clock.now()
    with sm.begin() as s:
        insert_readings(
            s,
            [
                LimitReading(ts=t, bucket=b, used_pct=u, resets_at=t + r, source=ReadingSource.PROBE)
                for b, u, r in ((FIVE_HOUR, 20.0, timedelta(hours=3)), (SEVEN_DAY, 30.0, timedelta(days=2)))
            ],
        )


def _collector(
    collector: Collector, clock: FakeClock, monkeypatch: pytest.MonkeyPatch, history: list[SlotObservation]
) -> Collector:
    def observations(bucket: str, history_len: timedelta = timedelta(weeks=8)) -> list[SlotObservation]:
        now = clock.now()
        return [o for o in history if now - history_len <= o.slot_start and o.slot_start + SLOT <= now]

    monkeypatch.setattr(collector, "user_observations", observations)
    collector.backtest_boost = FAST
    return collector


# ------------------------------------------------------------------------------- backtest coverage


def test_backtest_records_the_slots_it_scored() -> None:
    # Two weeks of data, a four-week backtest: only the last two weeks are scored.
    obs = _history(T0 - timedelta(weeks=2), T0)
    r = backtest(FIVE_HOUR, obs, T0, boost=FAST)
    assert r.start == T0 - timedelta(weeks=4)
    assert r.scored_start is not None and r.scored_end == T0
    # v2 needs a fit with samples, but the first target is the first observed slot after the window start.
    assert r.scored_start == T0 - timedelta(weeks=2)
    empty = backtest(FIVE_HOUR, [], T0, boost=FAST)
    assert empty.scored_start is None and empty.scored_end is None


def _report(**kw: object) -> BacktestReport:
    base = BacktestReport(
        bucket=FIVE_HOUR,
        computed_at=T0,
        start=T0 - timedelta(weeks=4),
        weeks=4,
        scores=(ModelScore(V1, 0.3, 0.5, 700, 28), ModelScore(V2, 0.2, 0.4, 700, 4)),
        scored_start=T0 - timedelta(weeks=4),
        scored_end=T0,
    )
    return BacktestReport(**{**base.__dict__, **kw})  # type: ignore[arg-type]


def test_score_from_report_maps_a_stored_run_for_the_gate() -> None:
    score = score_from_report(_report())
    assert score is not None
    assert (score.window_start, score.window_end) == (T0 - timedelta(weeks=4), T0)
    assert score.points == 700
    assert score.v1_loss == pytest.approx(0.4) and score.v2_loss == pytest.approx(0.3)
    assert evaluate(score, T0 + timedelta(hours=1)).eligible


def test_score_from_report_without_both_models_is_none() -> None:
    assert score_from_report(None) is None
    assert score_from_report(_report(scores=(ModelScore(V1, 0.3, 0.5, 700, 28),))) is None
    no_points = (ModelScore(V1, None, None, 0, 28), ModelScore(V2, None, None, 0, 4))
    assert score_from_report(_report(scores=no_points)) is None


def test_partial_or_legacy_coverage_cannot_qualify() -> None:
    week = score_from_report(_report(scored_start=T0 - timedelta(weeks=1)))
    assert week is not None
    assert "covers 7 days" in evaluate(week, T0).reasons[0]
    # Stored before migration 0009: the scored stretch is unknown, so the report never qualifies.
    legacy = score_from_report(_report(scored_start=None, scored_end=None))
    assert legacy is not None and not evaluate(legacy, T0).eligible


# ----------------------------------------------------------------------------------- live forecast


def test_forecast_slots_cover_the_near_term_and_are_sane() -> None:
    obs = _history(T0 - timedelta(weeks=4), T0)
    series = UsageSeries.build(obs, T0)
    model = fit_contextual(FIVE_HOUR, series, T0, FAST)
    now = T0 + timedelta(minutes=7)
    slots = forecast_slots(model, series, now, now + timedelta(hours=5))
    assert [s.slot_start for s in slots] == [T0 + i * SLOT for i in range(21)]
    assert all(s.bucket == FIVE_HOUR and s.basis is SlotBasis.CONTEXTUAL for s in slots)
    assert all(0 <= s.p50_pct <= s.p90_pct <= 100 for s in slots)
    assert forecast_slots(model, series, now, T0) == []  # nothing before the end


def test_forecast_slots_only_see_the_past() -> None:
    obs = _history(T0 - timedelta(weeks=4), T0)
    model = fit_contextual(FIVE_HOUR, UsageSeries.build(obs, T0), T0, FAST)
    future = [SlotObservation(T0 + i * SLOT, 50.0) for i in range(40)]
    a = forecast_slots(model, UsageSeries.build(obs, T0), T0, T0 + timedelta(hours=5))
    b = forecast_slots(
        model, UsageSeries.build(obs + future, T0 + timedelta(hours=10)), T0, T0 + timedelta(hours=5)
    )
    assert a == b


def test_forecast_slots_after_a_gap_and_without_a_fit() -> None:
    obs = _history(T0 - timedelta(weeks=4), T0 - timedelta(hours=6))  # readings stopped 6 h ago
    series = UsageSeries.build(obs, T0)
    model = fit_contextual(FIVE_HOUR, series, T0, FAST)
    slots = forecast_slots(model, series, T0, T0 + timedelta(hours=1))
    assert len(slots) == 4
    empty = fit_contextual(FIVE_HOUR, UsageSeries.build([], T0), T0, FAST)
    assert forecast_slots(empty, UsageSeries.build([], T0), T0, T0 + timedelta(hours=1)) == []


# ------------------------------------------------------------------------------- collector adapter


def test_adapter_reads_the_stored_backtest_and_refits_daily(
    sm: sessionmaker[Session], paths: Paths, clock: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    c = _collector(
        Collector(sm, paths, Settings(), clock, EventBus()),
        clock,
        monkeypatch,
        _history(T0 - timedelta(weeks=7), T0 + timedelta(days=3)),
    )
    v2 = CollectorContextual(c)
    assert v2.backtest(FIVE_HOUR) is None
    c.run_backtests()
    score = v2.backtest(FIVE_HOUR)
    assert score is not None and score.bucket == FIVE_HOUR and score.computed_at == T0
    assert score.window_end == T0 and score.window_start == T0 - timedelta(weeks=4)
    assert score.points >= 500

    fits: list[datetime] = []
    real_fit = fit_contextual

    def counting_fit(*args: object, **kw: object) -> object:
        fits.append(clock.now())
        return real_fit(*args, **kw)  # type: ignore[arg-type]

    monkeypatch.setattr("surplus.collector.contextual.fit_contextual", counting_fit)
    slots = v2.forecast(FIVE_HOUR, clock.now(), clock.now() + timedelta(hours=5))
    assert slots is not None and len(slots) == 20
    clock.advance(timedelta(hours=3))
    later = v2.forecast(FIVE_HOUR, clock.now(), clock.now() + timedelta(hours=5))
    assert later is not None and later[0].slot_start == T0 + timedelta(hours=3)
    assert len(fits) == 1  # cached
    clock.advance(timedelta(hours=21))
    v2.forecast(FIVE_HOUR, clock.now(), clock.now() + timedelta(hours=5))
    assert len(fits) == 2  # refitted after a day


def test_promoted_v2_drives_the_near_term_of_the_live_plan(
    sm: sessionmaker[Session], paths: Paths, clock: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    c = _collector(
        Collector(sm, paths, Settings(), clock, EventBus()),
        clock,
        monkeypatch,
        _history(T0 - timedelta(weeks=7), T0 + timedelta(days=3)),
    )
    _readings(sm, clock)
    c.run_backtests()
    svc = PlanService(sm, clock, c, CollectorContextual(c))
    verdict = svc.verdict(FIVE_HOUR)
    assert verdict.eligible, verdict.reasons  # v2 learns the day off from the morning; v1 cannot
    with sm.begin() as s:
        preferences.set_forecast_model(s, ForecastModel.V2)
    live = svc.current()
    five = live.near_term[0]
    assert five.bucket == FIVE_HOUR and five.live is ForecastModel.V2, five.reasons
    near = [f for f in live.forecast if f.slot_start < clock.now() + timedelta(hours=5)]
    assert near and all(f.basis is SlotBasis.CONTEXTUAL for f in near)
    with sm() as s:  # what the plan used is stored as v2 (T-054)
        stored = stored_forecasts(s, FIVE_HOUR, T0, T0 + timedelta(hours=5), model=V2)
    assert stored == {f.slot_start: (f.p50_pct, f.p90_pct) for f in near}
    # A day later the backtest is stale: v1 again until the next daily run.
    clock.advance(timedelta(hours=25))
    _readings(sm, clock)
    assert all(n.live is ForecastModel.V1 for n in svc.current().near_term)


def test_app_connects_the_v2_model_by_default(
    paths: Paths, clock: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = create_app(paths, Settings(), clock, background=False)
    planner: PlanService = app.state.planner
    assert isinstance(planner.contextual, CollectorContextual)
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        h = {"Authorization": f"Bearer {load_or_create_token(paths.api_token_file)}"}
        refused = client.put("/api/forecast/model", json={"model": "v2"}, headers=h)
        assert refused.status_code == 409 and "no v2 backtest" in refused.json()["detail"]

        _collector(
            app.state.collector, clock, monkeypatch, _history(T0 - timedelta(weeks=7), T0 + timedelta(days=3))
        ).run_backtests()
        assert client.get("/api/forecast/backtest", headers=h).json()["live_model"] == "v1"
        promoted = client.put("/api/forecast/model", json={"model": "v2"}, headers=h)
        assert promoted.status_code == 200, promoted.json()
        body = promoted.json()["buckets"][0]["backtest"]
        assert body["points"] >= 500 and body["v2_loss"] < body["v1_loss"]
        assert client.get("/api/forecast/backtest", headers=h).json()["live_model"] == "v2"
