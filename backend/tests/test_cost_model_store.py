"""Cost model persistence and the collector's nightly refit (plan §5.3): R² and coefficients are stored."""

from __future__ import annotations

from datetime import timedelta

import numpy as np
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from surplus.clock import FakeClock
from surplus.collector.service import COST_MODEL_REFIT_EVERY, Collector
from surplus.collector.store import (
    cost_model_inputs,
    insert_events,
    insert_readings,
    insert_snapshot,
    latest_cost_model,
    save_cost_model,
)
from surplus.config import Paths, Settings
from surplus.db.models import CostModelRow, LimitReadingRow, UsageEventRow
from surplus.domain.events import EventBus
from surplus.domain.models import (
    FIVE_HOUR,
    SEVEN_DAY,
    LimitReading,
    ReadingSource,
    SurfaceShare,
    TokenCounts,
    UsageEvent,
    UsageSnapshot,
    UsageSourceKind,
)
from surplus.predictor.cost_model import (
    PRICE_RATIO_WEIGHTS,
    CoefficientSource,
    FitWindow,
    fit_cost_model,
)

from conftest import T0

OPUS = 1e-5  # % of the 5-h limit per weighted opus token


def _seed(sm: sessionmaker[Session], noise: bool = False) -> None:
    """Two days of 15-minute readings ending at T0, with opus usage that costs exactly OPUS per token."""
    rng = np.random.default_rng(2)
    start = T0 - timedelta(days=2)
    readings, events = [], []
    used, reset = 0.0, start + timedelta(hours=5)
    for k in range(4 * 48):
        ts = start + timedelta(minutes=15 * k)
        if ts >= reset:
            used, reset = 0.0, reset + timedelta(hours=5)
        shown = float(rng.uniform(0, 100)) if noise else round(used, 6)
        readings.append(
            LimitReading(ts=ts, bucket=FIVE_HOUR, used_pct=shown, resets_at=reset, source=ReadingSource.PROBE)
        )
        t = TokenCounts(input=int(rng.integers(1, 2000)), output=int(rng.integers(0, 5000)))
        events.append(
            UsageEvent(
                message_id=f"m{k}",
                ts=ts + timedelta(minutes=3),
                source=UsageSourceKind.CC_LOG,
                session_id="s",
                model="claude-opus-5-5",
                tokens=t,
            )
        )
        used += OPUS * PRICE_RATIO_WEIGHTS.apply(t)
    with sm.begin() as session:
        insert_readings(session, readings)
        insert_events(session, events)


def _collector(sm: sessionmaker[Session], paths: Paths, clock: FakeClock) -> Collector:
    return Collector(sm, paths, Settings(), clock, EventBus())


def test_save_and_load_roundtrip(sm: sessionmaker[Session], clock: FakeClock) -> None:
    w = [
        FitWindow(FIVE_HOUR, T0, T0, OPUS * 100 * k, {"opus": TokenCounts(input=100 * k)})
        for k in range(1, 10)
    ]
    fit = fit_cost_model(FIVE_HOUR, w, clock)
    with sm.begin() as session:
        assert save_cost_model(session, fit) == 4
    with sm() as session:
        loaded = latest_cost_model(session, FIVE_HOUR)
        assert latest_cost_model(session, "seven_day") is None
    assert loaded == fit


def test_empty_fit_stores_nothing(sm: sessionmaker[Session], clock: FakeClock) -> None:
    with sm.begin() as session:
        assert save_cost_model(session, fit_cost_model(FIVE_HOUR, [], clock)) == 0
    with sm() as session:
        assert latest_cost_model(session, FIVE_HOUR) is None


def test_cost_model_inputs_filters_bucket_and_range(sm: sessionmaker[Session]) -> None:
    _seed(sm)
    with sm() as session:
        readings, events = cost_model_inputs(session, FIVE_HOUR, T0 - timedelta(hours=1), T0)
        other, _ = cost_model_inputs(session, "seven_day", T0 - timedelta(days=3), T0)
    assert len(readings) == 4
    assert len(events) == 4
    assert other == []


def test_refit_recovers_and_stores_r2(sm: sessionmaker[Session], paths: Paths, clock: FakeClock) -> None:
    _seed(sm)
    collector = _collector(sm, paths, clock)
    assert collector.cost_model_due()
    (fit,) = collector.refit_cost_models()
    assert not fit.low_confidence
    assert fit.coefficients["opus"].pct_per_weighted_token == pytest.approx(OPUS, rel=1e-3)
    assert fit.coefficients["opus"].source is CoefficientSource.FIT
    stored = collector.cost_model(FIVE_HOUR)
    assert stored is not None
    assert stored.r2 == pytest.approx(fit.r2)
    assert stored.r2 is not None
    assert stored.r2 > 0.99
    with sm() as session:
        rows = list(session.scalars(select(CostModelRow)))
    assert {r.model for r in rows} == {"haiku", "sonnet", "opus", "other"}
    assert all(r.r2 == pytest.approx(fit.r2) and not r.low_confidence for r in rows)


def test_refit_flags_low_r2(sm: sessionmaker[Session], paths: Paths, clock: FakeClock) -> None:
    _seed(sm, noise=True)
    collector = _collector(sm, paths, clock)
    fits = collector.refit_cost_models()
    assert len(fits) == 1
    stored = collector.cost_model(FIVE_HOUR)
    assert stored is not None
    assert stored.low_confidence
    assert stored.r2 is not None
    assert stored.r2 < 0.7


def test_refit_is_nightly(sm: sessionmaker[Session], paths: Paths, clock: FakeClock) -> None:
    collector = _collector(sm, paths, clock)
    assert collector.cost_model_due()
    assert collector.refit_cost_models() == []  # no readings: nothing stored, but the attempt counts
    assert not collector.cost_model_due()
    clock.advance(COST_MODEL_REFIT_EVERY - timedelta(minutes=1))
    assert not collector.cost_model_due()
    clock.advance(timedelta(minutes=1))
    assert collector.cost_model_due()


# ------------------------------------------------------------------ predictor inputs from the store (ADR 0011)


def test_user_observations_and_forecast_from_the_store(
    sm: sessionmaker[Session], paths: Paths, clock: FakeClock
) -> None:
    _seed(sm)
    col = _collector(sm, paths, clock)
    col.refit_cost_models()
    obs = col.user_observations(FIVE_HOUR)
    # Two days of 15-min readings: almost every slot is observed; the opus usage is all manual (user) usage.
    assert len(obs) >= 4 * 48 - 12
    assert sum(o.manual_pct for o in obs) > 0
    model = col.forecast_model(FIVE_HOUR)
    assert model.cold_start and model.history_days == pytest.approx(len(obs) / 96, rel=0.01)
    assert col.forecast_model(FIVE_HOUR) is model  # cached within the hour
    clock.advance(timedelta(hours=1, minutes=1))
    assert col.forecast_model(FIVE_HOUR) is not model


def test_observations_are_reused_until_there_is_new_data(
    sm: sessionmaker[Session], paths: Paths, clock: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed(sm)
    col = _collector(sm, paths, clock)
    col.refit_cost_models()
    made: list[str] = []
    observe = col._observe
    monkeypatch.setattr(col, "_observe", lambda *a: made.append(a[0]) or observe(*a))

    def check(times: int) -> None:
        for _ in range(2):  # always the same as what a new collector finds
            got = col.user_observations(FIVE_HOUR)
            assert got == _collector(sm, paths, clock).user_observations(FIVE_HOUR)
            got.clear()  # the caller's own list
        assert len(made) == times

    check(1)
    clock.advance(timedelta(minutes=1))
    check(1)
    with sm.begin() as s:
        s.add(LimitReadingRow(ts=clock.now(), bucket=FIVE_HOUR, used_pct=99.0, source="probe"))
    check(2)
    with sm.begin() as s:
        used = s.scalars(select(UsageEventRow).limit(1)).one()
        s.add(
            UsageEventRow(
                message_id="new", ts=clock.now(), source=used.source, session_id="s", model=used.model
            )
        )
    check(3)
    clock.advance(timedelta(minutes=15))  # another slot is complete
    check(4)
    col.refit_cost_models()
    check(5)


def test_activity_from_manual_events(sm: sessionmaker[Session], paths: Paths, clock: FakeClock) -> None:
    _seed(sm)
    col = _collector(sm, paths, clock)
    # The newest manual event is at T0 - 12 min (3 min into the last 15-min slot): 10 min is the window.
    assert not col.activity().active
    clock.set(T0 - timedelta(minutes=8))
    a = col.activity()
    assert a.active and "manual Claude Code use 4 min ago" in (a.reason or "")


# ------------------------------------------------------------------ invisible usage in the weekly fit (ADR 0027)

WEEKLY_OPUS = 2e-7  # % of the weekly limit per weighted opus token


def _seed_weekly(sm: sessionmaker[Session]) -> None:
    """Two days of 15-min weekly readings; every 8th window also has 1.5 points of chat (invisible) usage,
    which the probe's surface breakdown shows."""
    rng = np.random.default_rng(5)
    start = T0 - timedelta(days=2)
    reset = T0 + timedelta(days=3)
    used = chat = 0.0
    events = []
    for k in range(4 * 48):
        ts = start + timedelta(minutes=15 * k)
        with sm.begin() as session:
            insert_snapshot(
                session,
                UsageSnapshot(
                    ts=ts,
                    subscription_type="max",
                    readings=[
                        LimitReading(
                            ts=ts,
                            bucket=SEVEN_DAY,
                            used_pct=used,
                            resets_at=reset,
                            source=ReadingSource.PROBE,
                        )
                    ],
                    weekly_breakdown=[
                        SurfaceShare(key="claude_code", display_name="Claude Code", pct_of_limit=used - chat),
                        SurfaceShare(key="chat", display_name="Chat", pct_of_limit=chat),
                    ],
                ),
            )
        t = TokenCounts(input=int(rng.integers(1, 20_000)), output=int(rng.integers(0, 200_000)))
        events.append(
            UsageEvent(
                message_id=f"w{k}",
                ts=ts + timedelta(minutes=3),
                source=UsageSourceKind.CC_LOG,
                session_id="s",
                model="claude-opus-5-5",
                tokens=t,
            )
        )
        used += WEEKLY_OPUS * PRICE_RATIO_WEIGHTS.apply(t)
        if k % 8 == 0:
            used += 1.5
            chat += 1.5
    with sm.begin() as session:
        insert_events(session, events)


def test_weekly_refit_drops_windows_with_invisible_usage(
    sm: sessionmaker[Session], paths: Paths, clock: FakeClock
) -> None:
    _seed_weekly(sm)
    (fit,) = _collector(sm, paths, clock).refit_cost_models()
    assert fit.bucket == SEVEN_DAY
    assert fit.coefficients["opus"].pct_per_weighted_token == pytest.approx(WEEKLY_OPUS, rel=1e-3)
    assert fit.n_windows == 4 * 48 - 1 - 24
    assert "dropped 24 windows with measured invisible usage" in fit.reasons
    stored = _collector(sm, paths, clock).cost_model(SEVEN_DAY)
    assert stored is not None
    assert stored.reasons == fit.reasons
