"""v2 contextual model and the v1-vs-v2 backtest (plan §6.2, ADR 0028)."""

from __future__ import annotations

import random
from datetime import UTC, datetime, timedelta

import numpy as np
import pytest

from surplus.predictor.backtest import (
    MIN_POINTS,
    V1,
    V1_STORED,
    V2,
    V2_STORED,
    BacktestReport,
    ModelScore,
    backtest,
    pinball,
    stored_loss,
    with_stored,
)
from surplus.predictor.baseline import SLOT, SlotObservation
from surplus.predictor.contextual import (
    BoostConfig,
    UsageSeries,
    feature_row,
    fit_contextual,
    fit_quantile_booster,
    origin_features,
)

NOW = datetime(2026, 12, 1, 0, 0, tzinfo=UTC)  # a Tuesday 00:00
FAST = BoostConfig(n_trees=30)


def _series(days: int, usage: object, seed: int = 1) -> list[SlotObservation]:
    rng = random.Random(seed)
    active: dict[object, bool] = {}
    out: list[SlotObservation] = []
    t = NOW - timedelta(days=days)
    while t < NOW:
        d = t.date()
        active.setdefault(d, rng.random() < 0.5)
        out.append(SlotObservation(t, usage(t, active[d], rng)))  # type: ignore[operator]
        t += SLOT
    return out


def _off_days(t: datetime, active: bool, rng: random.Random) -> float:
    """Whole days off at random: whether today is a work day shows in the morning's usage."""
    return 1.0 if active and 9 <= t.hour < 18 else 0.0


def _noise(t: datetime, active: bool, rng: random.Random) -> float:
    """A pure weekly pattern with independent noise: the context says nothing more."""
    return rng.random() * 2 if 9 <= t.hour < 18 and t.weekday() < 5 else 0.0


def test_pinball_loss() -> None:
    assert pinball(2.0, 1.0, 0.9) == pytest.approx(0.9)  # under-forecast: q per point
    assert pinball(0.0, 1.0, 0.9) == pytest.approx(0.1)  # over-forecast: 1 - q per point
    assert pinball(1.0, 1.0, 0.5) == 0.0


def test_booster_learns_conditional_quantiles() -> None:
    rng = np.random.default_rng(0)
    x = rng.uniform(0, 10, size=(2000, 1))
    y = np.where(x[:, 0] > 5, 4.0, 0.0) + rng.uniform(0, 1, size=2000)
    m90 = fit_quantile_booster(x, y, 0.9)
    lo, hi = m90.predict(np.array([[2.0], [8.0]]))
    assert lo == pytest.approx(0.9, abs=0.15) and hi == pytest.approx(4.9, abs=0.15)
    with pytest.raises(ValueError, match="q must be"):
        fit_quantile_booster(x, y, 1.0)


def test_lag_features_only_see_the_past() -> None:
    obs = _series(14, _off_days)
    s = UsageSeries.build(obs, NOW)
    cum = s.cumulative()
    i = s.index(NOW - timedelta(hours=10))  # 14:00 on Monday
    last1, last4, last24, _ = origin_features(s, cum, i)
    assert last1 == pytest.approx(s.values[i - 4 : i].sum())
    assert last4 == pytest.approx(s.values[i - 16 : i].sum())
    assert last24 == pytest.approx(s.values[i - 96 : i].sum())
    # Observations after the origin do not change its features.
    later = [o if o.slot_start < s.at(i) else SlotObservation(o.slot_start, 9.0) for o in obs]
    s2 = UsageSeries.build(later, NOW)
    assert origin_features(s2, s2.cumulative(), i) == origin_features(s, cum, i)
    row = feature_row(s, (0, 0, 0, 0), s.at(i), 3)
    assert row[:4] == [56.0, 0.0, 3.0, 53.0]  # 14:00 → slot 56, Monday, 3 slots ahead of 13:15


def test_v2_learns_the_day_from_the_morning() -> None:
    obs = _series(56, _off_days)
    m = fit_contextual("five_hour", UsageSeries.build(obs, NOW), NOW)
    s = UsageSeries.build(obs, NOW)
    cum = s.cumulative()
    for day in range(1, 8):
        origin = s.index(NOW - timedelta(days=day) + timedelta(hours=12))
        worked = s.values[origin - 4] > 0
        x = np.asarray(
            [feature_row(s, origin_features(s, cum, origin), s.at(origin + k), k) for k in range(8)]
        )
        _, p90 = m.predict(x)
        assert (p90 > 0.5).all() if worked else (p90 < 0.5).all(), (day, worked, p90)


def test_backtest_promotes_v2_only_when_it_wins() -> None:
    ctx = backtest("five_hour", _series(42, _off_days), NOW, weeks=2, boost=FAST)
    plain = backtest("five_hour", _series(42, _noise), NOW, weeks=2, boost=FAST)
    for r in (ctx, plain):
        v1, v2 = r.score(V1), r.score(V2)
        assert v1 is not None and v2 is not None
        assert v1.points == v2.points >= MIN_POINTS
        assert v1.fits == 14 and v2.fits == 2  # daily and weekly refits
    assert ctx.v2_better
    assert not plain.v2_better


def test_backtest_has_no_look_ahead() -> None:
    obs = _series(28, _noise)
    future = [SlotObservation(NOW + i * SLOT, 50.0) for i in range(200)]
    a = backtest("five_hour", obs, NOW, weeks=1, boost=FAST)
    b = backtest("five_hour", obs + future, NOW, weeks=1, boost=FAST)
    assert a.scores == b.scores


def test_backtest_without_data() -> None:
    r = backtest("five_hour", [], NOW, boost=FAST)
    assert all(s.points == 0 and s.score is None for s in r.scores)
    assert not r.v2_better


def test_stored_loss_scores_completed_slots_in_range() -> None:
    obs = [
        SlotObservation(NOW - timedelta(hours=1), 2.0),
        SlotObservation(NOW - timedelta(weeks=5), 2.0),  # before the period
        SlotObservation(NOW - timedelta(hours=2), 1.0),  # no stored forecast
    ]
    forecasts = {NOW - timedelta(hours=1): (1.0, 3.0), NOW - timedelta(weeks=5): (0.0, 0.0)}
    s = stored_loss(forecasts, obs, NOW + timedelta(minutes=7))
    assert s.model == V1_STORED and s.points == 1
    assert s.p50_loss == pytest.approx(0.5) and s.p90_loss == pytest.approx(0.1)
    v2 = stored_loss(forecasts, obs, NOW, model=V2_STORED)
    assert v2.model == V2_STORED and v2.points == 1 and v2.score == s.score


def test_v2_better_needs_enough_points() -> None:
    few = BacktestReport("five_hour", NOW, NOW, 4, (ModelScore(V1, 1, 1, 10, 1), ModelScore(V2, 0, 0, 10, 1)))
    assert not few.v2_better
    # A good live stretch of v2 never counts towards its promotion.
    assert not with_stored(few, ModelScore(V2_STORED, 0, 0, 5000, 0)).v2_better
    assert with_stored(few, ModelScore(V1_STORED, None, None, 0, 0)).score(V1_STORED) is not None
