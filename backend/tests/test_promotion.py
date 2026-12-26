"""The promotion path for v2 in the near-term plan (ADR 0029): the gate, the splice, the plan, API and CLI."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from hypothesis import given
from hypothesis import strategies as st
from sqlalchemy import select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker
from typer.testing import CliRunner

from surplus import preferences
from surplus.api.app import create_app
from surplus.api.auth import load_or_create_token
from surplus.clock import FakeClock
from surplus.collector.service import Collector
from surplus.collector.store import insert_readings
from surplus.config import Paths, Settings
from surplus.db.models import ForecastFitRow, ForecastRow, SettingRow
from surplus.domain.events import EventBus
from surplus.domain.models import FIVE_HOUR, SEVEN_DAY, LimitReading, ReadingSource
from surplus.planning import BACKTEST_CACHE_TTL, PlanService
from surplus.predictor.baseline import SLOT, SlotBasis, SlotForecast
from surplus.predictor.promotion import (
    BACKTEST_WINDOW,
    MIN_POINTS,
    BacktestScore,
    ForecastModel,
    NoContextualModel,
    Verdict,
    evaluate,
    near_term,
)

from conftest import T0

WIN = Verdict(True, ("v2 beats v1",))


def _readings(sm: sessionmaker[Session], clock: FakeClock) -> None:
    """A 5-hour and a weekly reading with reset times, so there is a plan."""
    t = clock.now()
    with sm.begin() as s:
        insert_readings(
            s,
            [
                LimitReading(ts=t, bucket=b, used_pct=u, resets_at=t + r, source=ReadingSource.PROBE)
                for b, u, r in ((FIVE_HOUR, 20.0, timedelta(hours=3)), (SEVEN_DAY, 30.0, timedelta(days=2)))
            ],
        )


def _score(bucket: str = FIVE_HOUR, now: datetime = T0, **kw: object) -> BacktestScore:
    base = BacktestScore(
        bucket=bucket,
        computed_at=now - timedelta(hours=1),
        window_start=now - BACKTEST_WINDOW,
        window_end=now - timedelta(hours=1),
        points=600,
        v1_loss=0.40,
        v2_loss=0.30,
    )
    return replace(base, **kw)  # type: ignore[arg-type]


def _slots(
    bucket: str, start: datetime, n: int, p50: float, p90: float, basis: SlotBasis
) -> list[SlotForecast]:
    return [SlotForecast(start + i * SLOT, bucket, p50, p90, basis) for i in range(n)]


# ------------------------------------------------------------------------------------------------ gate


def test_v2_that_wins_a_fresh_four_week_backtest_is_eligible() -> None:
    v = evaluate(_score(), T0)
    assert v.eligible and "600 forecast slots" in v.reasons[0]


def test_no_backtest_is_not_eligible() -> None:
    v = evaluate(None, T0)
    assert not v.eligible and "no v2 backtest" in v.reasons[0]


@pytest.mark.parametrize(
    ("change", "why"),
    [
        ({"v2_loss": 0.40}, "does not beat v1"),  # a tie keeps v1
        ({"v2_loss": 0.50}, "does not beat v1"),
        ({"points": MIN_POINTS - 1}, "499 forecast slots"),
        ({"computed_at": T0 - timedelta(hours=25)}, "25 h old"),
        ({"computed_at": T0 + timedelta(minutes=5)}, "future"),
        ({"window_start": T0 - timedelta(weeks=3)}, "not the last 28"),
        ({"window_end": T0 - timedelta(days=3)}, "not the last 28"),
        ({"v2_loss": float("nan")}, "not a number"),
        ({"v1_loss": float("inf")}, "not a number"),
    ],
)
def test_gate_refuses(change: dict[str, object], why: str) -> None:
    v = evaluate(_score(**change), T0)
    assert not v.eligible
    assert any(why in r for r in v.reasons), v.reasons


# ---------------------------------------------------------------------------------------------- splice


def _v1(bucket: str = FIVE_HOUR) -> list[SlotForecast]:
    return _slots(bucket, T0, 4 * 24, 0.5, 2.0, SlotBasis.HISTORY)


def _v2(bucket: str = FIVE_HOUR, n: int = 4 * 24) -> list[SlotForecast]:
    return _slots(bucket, T0, n, 0.1, 0.4, SlotBasis.HISTORY)


def test_v1_stays_live_unless_promoted() -> None:
    c = near_term(FIVE_HOUR, _v1(), _v2(), ForecastModel.V1, WIN, T0)
    assert c.live is ForecastModel.V1 and list(c.forecast) == _v1()


def test_promoted_v2_replaces_only_the_next_five_hours() -> None:
    c = near_term(FIVE_HOUR, _v1(), _v2(), ForecastModel.V2, WIN, T0)
    assert c.live is ForecastModel.V2 and c.preferred is ForecastModel.V2
    near, rest = c.forecast[:20], c.forecast[20:]
    assert all(f.p90_pct == 0.4 and f.basis is SlotBasis.CONTEXTUAL for f in near)
    assert list(rest) == _v1()[20:]
    assert [f.slot_start for f in c.forecast] == [f.slot_start for f in _v1()]


def test_promoted_v2_is_held_back_when_it_loses() -> None:
    lost = evaluate(_score(v2_loss=0.9), T0)
    c = near_term(FIVE_HOUR, _v1(), _v2(), ForecastModel.V2, lost, T0)
    assert c.live is ForecastModel.V1 and c.preferred is ForecastModel.V2
    assert list(c.forecast) == _v1() and "held back" in c.reasons[0]


@pytest.mark.parametrize(
    ("v2", "why"),
    [
        (None, "no forecast"),
        (_v2(n=19), "1 of the next 20 slots"),
        (_v2(bucket=SEVEN_DAY), "another bucket"),
        ([replace(f, p90_pct=float("nan")) for f in _v2()], "invalid"),
        ([replace(f, p50_pct=1.0, p90_pct=0.5) for f in _v2()], "invalid"),
        ([replace(f, p90_pct=-1.0, p50_pct=-1.0) for f in _v2()], "invalid"),
        ([replace(f, p90_pct=101.0) for f in _v2()], "invalid"),
    ],
)
def test_incomplete_or_invalid_v2_keeps_v1(v2: Sequence[SlotForecast] | None, why: str) -> None:
    c = near_term(FIVE_HOUR, _v1(), v2, ForecastModel.V2, WIN, T0)
    assert c.live is ForecastModel.V1 and list(c.forecast) == _v1()
    assert any(why in r for r in c.reasons), c.reasons


def test_wrong_bucket_inside_the_near_term_keeps_v1() -> None:
    mixed = [replace(f, bucket=SEVEN_DAY) if i == 3 else f for i, f in enumerate(_v2())]
    c = near_term(FIVE_HOUR, _v1(), mixed, ForecastModel.V2, WIN, T0)
    assert c.live is ForecastModel.V1 and "another bucket" in c.reasons[0]


@given(
    offset=st.integers(min_value=0, max_value=14),
    p90s=st.lists(st.floats(min_value=0, max_value=100), min_size=40, max_size=40),
)
def test_splice_never_changes_the_slot_grid_or_the_far_term(offset: int, p90s: list[float]) -> None:
    now = T0 + timedelta(minutes=offset)
    v2 = [SlotForecast(T0 + i * SLOT, FIVE_HOUR, 0.0, p, SlotBasis.HISTORY) for i, p in enumerate(p90s)]
    c = near_term(FIVE_HOUR, _v1(), v2, ForecastModel.V2, WIN, now)
    assert [f.slot_start for f in c.forecast] == [f.slot_start for f in _v1()]
    horizon_end = now + timedelta(hours=5)
    assert all(f == g for f, g in zip(c.forecast, _v1(), strict=True) if f.slot_start >= horizon_end)


# ------------------------------------------------------------------------------------------ preference


def test_preference_defaults_to_v1_and_survives_bad_values(sm: sessionmaker[Session]) -> None:
    with sm.begin() as s:
        assert preferences.forecast_model(s) is ForecastModel.V1
        preferences.set_forecast_model(s, ForecastModel.V2)
    with sm.begin() as s:
        assert preferences.forecast_model(s) is ForecastModel.V2
        row = s.get(SettingRow, preferences.FORECAST_MODEL_KEY)
        assert row is not None
        row.value_json = '"v9"'
    with sm() as s:
        assert preferences.forecast_model(s) is ForecastModel.V1


# ------------------------------------------------------------------------------------------- live plan


class FakeV2:
    """A v2 model with a fixed backtest score and a flat, low forecast."""

    def __init__(self, clock: FakeClock, score: BacktestScore | None, p90: float = 0.0) -> None:
        self.clock, self.score, self.p90 = clock, score, p90
        self.asked: list[str] = []
        self.spans: list[timedelta] = []
        self.backtests: list[str] = []

    def backtest(self, bucket: str) -> BacktestScore | None:
        self.backtests.append(bucket)
        return None if self.score is None else replace(self.score, bucket=bucket)

    def forecast(self, bucket: str, start: datetime, end: datetime) -> Sequence[SlotForecast] | None:
        self.asked.append(bucket)
        self.spans.append(end - start)
        first = start.replace(minute=start.minute - start.minute % 15, second=0, microsecond=0)
        n = int((end - first) / SLOT) + 1
        return _slots(bucket, first, n, 0.0, self.p90, SlotBasis.HISTORY)


def _service(sm: sessionmaker[Session], paths: Paths, clock: FakeClock, v2: FakeV2 | None) -> PlanService:
    return PlanService(sm, clock, Collector(sm, paths, Settings(), clock, EventBus()), v2)


def _promote(sm: sessionmaker[Session], model: ForecastModel = ForecastModel.V2) -> None:
    with sm.begin() as s:
        preferences.set_forecast_model(s, model)


def test_plan_uses_v1_by_default_even_when_v2_wins(
    sm: sessionmaker[Session], paths: Paths, clock: FakeClock
) -> None:
    _readings(sm, clock)
    v2 = FakeV2(clock, _score(now=clock.now()))
    live = _service(sm, paths, clock, v2).current()
    assert [c.live for c in live.near_term] == [ForecastModel.V1, ForecastModel.V1]
    assert v2.asked == []  # not even asked for a forecast
    assert all(f.basis is not SlotBasis.CONTEXTUAL for f in live.forecast)


def test_promoted_v2_forecasts_the_near_term_and_frees_room(
    sm: sessionmaker[Session], paths: Paths, clock: FakeClock
) -> None:
    _readings(sm, clock)
    v1_plan = _service(sm, paths, clock, None).current().plan
    _promote(sm)
    v2 = FakeV2(clock, _score(now=clock.now()))
    live = _service(sm, paths, clock, v2).current()
    assert v2.spans == [timedelta(hours=5), timedelta(hours=5)]  # only the near term is asked for
    assert [(c.bucket, c.live) for c in live.near_term] == [
        (FIVE_HOUR, ForecastModel.V2),
        (SEVEN_DAY, ForecastModel.V2),
    ]
    near = [f for f in live.forecast if f.slot_start < clock.now() + timedelta(hours=5)]
    assert near and all(f.basis is SlotBasis.CONTEXTUAL and f.p90_pct == 0.0 for f in near)
    far = [f for f in live.forecast if f.slot_start >= clock.now() + timedelta(hours=5)]
    assert far and all(f.basis is not SlotBasis.CONTEXTUAL for f in far)
    # Cold start (no history) predicts the whole window for v1; a confident v2 leaves agents some room.
    assert live.plan is not None and v1_plan is not None
    assert live.plan.windows[0].manual_p90 < v1_plan.windows[0].manual_p90


def test_a_plan_that_runs_into_the_next_slot_keeps_v2(
    sm: sessionmaker[Session], paths: Paths, clock: FakeClock
) -> None:
    class Slow(FakeV2):
        def backtest(self, bucket: str) -> BacktestScore | None:
            clock.advance(timedelta(seconds=2))
            return super().backtest(bucket)

    clock.advance(timedelta(minutes=14, seconds=59))
    _readings(sm, clock)
    _promote(sm)
    live = _service(sm, paths, clock, Slow(clock, _score(now=clock.now()))).current()
    assert [c.live for c in live.near_term] == [ForecastModel.V2, ForecastModel.V2]


def test_promoted_v2_falls_back_to_v1_when_it_stops_winning(
    sm: sessionmaker[Session], paths: Paths, clock: FakeClock
) -> None:
    _readings(sm, clock)
    _promote(sm)
    v2 = FakeV2(clock, _score(now=clock.now()))
    svc = _service(sm, paths, clock, v2)
    assert svc.current().near_term[0].live is ForecastModel.V2
    v2.score = _score(now=clock.now(), v2_loss=0.5)
    svc.collector.backtest_version += 1  # a new backtest was stored
    live = svc.current()
    assert all(c.live is ForecastModel.V1 and c.preferred is ForecastModel.V2 for c in live.near_term)
    assert "does not beat v1" in live.near_term[0].reasons[0]
    assert all(f.basis is not SlotBasis.CONTEXTUAL for f in live.forecast)


# ------------------------------------------------------------------- stored v2 forecasts (T-054)


def _v2_fits(sm: sessionmaker[Session], bucket: str = FIVE_HOUR) -> list[ForecastFitRow]:
    with sm() as s:
        return list(
            s.scalars(
                select(ForecastFitRow)
                .where(ForecastFitRow.model == "v2", ForecastFitRow.bucket == bucket)
                .order_by(ForecastFitRow.ts_fitted)
            )
        )


def test_a_live_v2_stores_the_near_term_the_plan_used(
    sm: sessionmaker[Session], paths: Paths, clock: FakeClock
) -> None:
    _readings(sm, clock)
    _promote(sm)
    v2 = FakeV2(clock, _score(now=clock.now()), p90=0.7)
    live = _service(sm, paths, clock, v2).current()
    end = clock.now() + timedelta(hours=5)
    for choice in live.near_term:
        fits = _v2_fits(sm, choice.bucket)
        assert [(f.ts_fitted, f.cold_start) for f in fits] == [(clock.now(), False)]
        with sm() as s:
            rows = list(
                s.scalars(
                    select(ForecastRow)
                    .where(ForecastRow.fit_id == fits[0].id)
                    .order_by(ForecastRow.slot_start)
                )
            )
        used = [f for f in choice.forecast if f.slot_start < end]
        assert len(rows) == 20 and {r.basis for r in rows} == {"contextual"}
        assert [(r.slot_start, r.p50_pct, r.p90_pct) for r in rows] == [
            (f.slot_start, f.p50_pct, f.p90_pct) for f in used
        ]


def test_v2_forecasts_are_stored_at_most_hourly_even_after_a_restart(
    sm: sessionmaker[Session], paths: Paths, clock: FakeClock
) -> None:
    _readings(sm, clock)
    _promote(sm)
    v2 = FakeV2(clock, _score(now=clock.now()))
    start = clock.now()
    svc = _service(sm, paths, clock, v2)
    svc.current()
    svc.current()
    clock.advance(timedelta(minutes=59))
    svc.current()
    _service(sm, paths, clock, v2).current()  # a new process knows it from the database
    assert [f.ts_fitted for f in _v2_fits(sm)] == [start]
    clock.advance(timedelta(minutes=1))
    svc.current()
    for bucket in (FIVE_HOUR, SEVEN_DAY):
        assert [f.ts_fitted for f in _v2_fits(sm, bucket)] == [start, start + timedelta(hours=1)]


def test_v2_forecasts_that_are_not_live_are_not_stored(
    sm: sessionmaker[Session], paths: Paths, clock: FakeClock
) -> None:
    _readings(sm, clock)
    v2 = FakeV2(clock, _score(now=clock.now()))
    svc = _service(sm, paths, clock, v2)
    svc.current()  # not promoted
    _promote(sm)
    v2.p90 = 101.0  # not a sane forecast
    assert svc.current().near_term[0].live is ForecastModel.V1
    v2.p90, v2.score = 0.0, _score(now=clock.now(), v2_loss=0.5)  # loses its backtest
    svc.backtests.clear()
    assert svc.current().near_term[0].live is ForecastModel.V1
    assert _v2_fits(sm) == [] and _v2_fits(sm, SEVEN_DAY) == []


def test_a_failed_store_never_costs_the_plan(
    sm: sessionmaker[Session], paths: Paths, clock: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    _readings(sm, clock)
    _promote(sm)
    svc = _service(sm, paths, clock, FakeV2(clock, _score(now=clock.now())))

    def locked(*_: object) -> int:
        raise OperationalError("INSERT", {}, Exception("database is locked"))

    monkeypatch.setattr(svc.collector, "store_contextual_forecast", locked)
    live = svc.current()
    assert live.plan is not None and live.near_term[0].live is ForecastModel.V2


# ---------------------------------------------------------------------- backtest cache (T-039)


def test_plans_reuse_the_backtest_score_until_a_new_backtest_is_stored(
    sm: sessionmaker[Session], paths: Paths, clock: FakeClock
) -> None:
    _readings(sm, clock)
    _promote(sm)
    v2 = FakeV2(clock, _score(now=clock.now()))
    svc = _service(sm, paths, clock, v2)
    for _ in range(3):
        assert svc.current().near_term[0].live is ForecastModel.V2
        clock.advance(timedelta(minutes=1))
    assert v2.backtests == [FIVE_HOUR, SEVEN_DAY]  # fetched once per bucket, not once per plan

    v2.score = _score(now=clock.now(), v2_loss=0.5)
    assert svc.current().near_term[0].live is ForecastModel.V2  # nothing announced a new backtest yet
    svc.collector.backtest_version += 1
    assert svc.current().near_term[0].live is ForecastModel.V1
    assert v2.backtests == [FIVE_HOUR, SEVEN_DAY] * 2


def test_a_stored_backtest_run_refreshes_the_cache(
    sm: sessionmaker[Session], paths: Paths, clock: FakeClock
) -> None:
    v2 = FakeV2(clock, None)
    svc = _service(sm, paths, clock, v2)
    assert not svc.verdict(FIVE_HOUR).eligible
    svc.collector.run_backtests()  # no history: stores reports, which is all the cache needs to know
    assert svc.collector.backtest_version == 1
    svc.verdict(FIVE_HOUR)
    assert v2.backtests == [FIVE_HOUR, FIVE_HOUR]


def test_cached_score_expires_after_the_ttl(
    sm: sessionmaker[Session], paths: Paths, clock: FakeClock
) -> None:
    v2 = FakeV2(clock, _score(now=clock.now()))
    svc = _service(sm, paths, clock, v2)
    svc.verdict(FIVE_HOUR)
    clock.advance(BACKTEST_CACHE_TTL - timedelta(seconds=1))
    svc.verdict(FIVE_HOUR)
    assert v2.backtests == [FIVE_HOUR]
    clock.advance(timedelta(seconds=1))
    svc.verdict(FIVE_HOUR)
    assert v2.backtests == [FIVE_HOUR, FIVE_HOUR]


def test_cached_score_is_refetched_when_the_clock_goes_backwards(
    sm: sessionmaker[Session], paths: Paths, clock: FakeClock
) -> None:
    v2 = FakeV2(clock, _score(now=clock.now()))
    svc = _service(sm, paths, clock, v2)
    svc.verdict(FIVE_HOUR)
    clock.set(clock.now() - timedelta(minutes=1))
    svc.verdict(FIVE_HOUR)
    assert v2.backtests == [FIVE_HOUR, FIVE_HOUR]


def test_the_gate_still_runs_on_every_plan_with_a_cached_score(
    sm: sessionmaker[Session], paths: Paths, clock: FakeClock
) -> None:
    # The score was computed 24 h - 1 min ago: eligible now, too old a minute later, without a refetch.
    v2 = FakeV2(clock, _score(now=clock.now(), computed_at=clock.now() - timedelta(hours=24, minutes=-1)))
    svc = _service(sm, paths, clock, v2)
    assert svc.verdict(FIVE_HOUR).eligible
    clock.advance(timedelta(minutes=2))
    verdict = svc.verdict(FIVE_HOUR)
    assert not verdict.eligible and "old" in verdict.reasons[0]
    assert v2.backtests == [FIVE_HOUR]


def test_clear_drops_every_cached_score(sm: sessionmaker[Session], paths: Paths, clock: FakeClock) -> None:
    v2 = FakeV2(clock, None)
    svc = _service(sm, paths, clock, v2)
    assert not svc.verdict(FIVE_HOUR).eligible and not svc.verdict(SEVEN_DAY).eligible
    v2.score = _score(now=clock.now())
    assert not svc.verdict(FIVE_HOUR).eligible  # cached
    svc.backtests.clear()
    assert svc.verdict(FIVE_HOUR).eligible and svc.verdict(SEVEN_DAY).eligible
    assert v2.backtests == [FIVE_HOUR, SEVEN_DAY] * 2


def test_a_failed_backtest_fetch_is_not_cached(
    sm: sessionmaker[Session], paths: Paths, clock: FakeClock
) -> None:
    class Flaky(FakeV2):
        def backtest(self, bucket: str) -> BacktestScore | None:
            if not self.backtests:
                self.backtests.append(bucket)
                raise RuntimeError("model not ready")
            return super().backtest(bucket)

    v2 = Flaky(clock, _score(now=clock.now()))
    svc = _service(sm, paths, clock, v2)
    with pytest.raises(RuntimeError):
        svc.verdict(FIVE_HOUR)
    assert svc.verdict(FIVE_HOUR).eligible
    assert svc.verdict(FIVE_HOUR).eligible
    assert v2.backtests == [FIVE_HOUR, FIVE_HOUR]


def test_without_a_v2_model_a_stored_promotion_changes_nothing(
    sm: sessionmaker[Session], paths: Paths, clock: FakeClock
) -> None:
    _readings(sm, clock)
    _promote(sm)
    svc = _service(sm, paths, clock, None)
    assert isinstance(svc.contextual, NoContextualModel)
    live = svc.current()
    assert all(c.live is ForecastModel.V1 for c in live.near_term)
    assert "no v2 backtest" in live.near_term[0].reasons[0]


# ------------------------------------------------------------------------------------------- API + CLI


def test_forecast_model_endpoint_promotes_only_a_winner(paths: Paths, clock: FakeClock) -> None:
    v2 = FakeV2(clock, None)
    app = create_app(paths, Settings(), clock, background=False, contextual=v2)
    with TestClient(app, base_url="http://127.0.0.1:8765") as c:
        h = {"Authorization": f"Bearer {load_or_create_token(paths.api_token_file)}"}
        body = c.get("/api/forecast/model", headers=h).json()
        assert body["preferred"] == "v1" and body["can_promote"] is False
        assert [b["bucket"] for b in body["buckets"]] == [FIVE_HOUR, SEVEN_DAY]
        assert body["buckets"][0]["backtest"] is None

        refused = c.put("/api/forecast/model", json={"model": "v2"}, headers=h)
        assert refused.status_code == 409 and "no v2 backtest" in refused.json()["detail"]
        assert c.put("/api/forecast/model", json={"model": "v3"}, headers=h).status_code == 422

        v2.score = _score(now=clock.now())
        assert c.get("/api/forecast/model", headers=h).json()["can_promote"] is False  # cached score
        promoted = c.put("/api/forecast/model", json={"model": "v2"}, headers=h).json()
        assert promoted["preferred"] == "v2" and promoted["can_promote"] is True
        assert promoted["buckets"][0]["backtest"]["points"] == 600

        _readings(app.state.collector.sm, clock)
        plan = c.get("/api/plan", headers=h).json()
        assert [n["live"] for n in plan["near_term"]] == ["v2", "v2"]
        assert any(f["basis"] == "contextual" for f in plan["forecast"])

        demoted = c.put("/api/forecast/model", json={"model": "v1"}, headers=h).json()
        assert demoted["preferred"] == "v1"
        plan = c.get("/api/plan", headers=h).json()
        assert [n["live"] for n in plan["near_term"]] == ["v1", "v1"]


def test_cli_forecast_shows_and_demotes_but_never_promotes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from surplus.cli import app

    for name in ("DATA", "CONFIG", "CLAUDE"):
        monkeypatch.setenv(f"SURPLUS_{name}_DIR", str(tmp_path / name))
    run = CliRunner()
    assert "v1 (the seasonal baseline)" in run.invoke(app, ["forecast-model"]).output
    refused = run.invoke(app, ["forecast-model", "v2"])
    assert refused.exit_code != 0
    assert run.invoke(app, ["forecast-model", "v7"]).exit_code != 0
    assert "v1" in run.invoke(app, ["forecast-model", "v1"]).output
