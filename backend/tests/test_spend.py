"""Fitted cost model in the manual/agent split and run spend, price-ratio prior as fallback (ADR 0043)."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta

import pytest
from sqlalchemy.orm import Session, sessionmaker

from surplus.clock import FakeClock
from surplus.collector.service import Collector
from surplus.collector.split import weighted_tokens
from surplus.collector.store import (
    insert_events,
    insert_snapshot,
    other_usage,
    run_usage,
    save_cost_model,
)
from surplus.config import Paths, Settings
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
    FAMILIES,
    PRICE_RATIO_WEIGHTS,
    CoefficientSource,
    CostModelFit,
    ModelCoefficient,
)
from surplus.predictor.spend import RunSpend, SpendSource, run_spend, split_weights

from conftest import T0

OPUS, HAIKU = "claude-opus-5-5", "claude-haiku-5-5"
T = TokenCounts(input=1000)


def make_fit(bucket: str, low_confidence: bool = False, opus: float = 0.002) -> CostModelFit:
    """Opus costs twice haiku here; by price it is five times."""
    per = {"haiku": 0.001, "sonnet": 0.0015, "opus": opus, "other": opus}
    return CostModelFit(
        bucket=bucket,
        fitted_at=T0,
        weights=PRICE_RATIO_WEIGHTS,
        coefficients={f: ModelCoefficient(f, per[f], CoefficientSource.FIT, 20) for f in FAMILIES},
        r2=0.3 if low_confidence else 0.9,
        n_windows=20,
        low_confidence=low_confidence,
    )


def test_split_weights_use_the_weekly_fit_when_both_are_trusted() -> None:
    weigh, source = split_weights(make_fit(FIVE_HOUR, opus=0.02), make_fit(SEVEN_DAY))
    assert source is SpendSource.FIT
    assert (weigh(OPUS, T), weigh(HAIKU, T)) == (pytest.approx(2.0), pytest.approx(1.0))
    assert weigh("claude-new-6", T) == pytest.approx(2.0)  # unknown family: `other`


@pytest.mark.parametrize(
    ("five", "weekly"),
    [
        (None, None),
        (make_fit(FIVE_HOUR), None),
        (None, make_fit(SEVEN_DAY)),
        (make_fit(FIVE_HOUR, low_confidence=True), make_fit(SEVEN_DAY)),
        (make_fit(FIVE_HOUR), make_fit(SEVEN_DAY, low_confidence=True)),
        (make_fit(FIVE_HOUR), replace(make_fit(SEVEN_DAY), coefficients={})),
    ],
)
def test_split_weights_fall_back_to_prices(five: CostModelFit | None, weekly: CostModelFit | None) -> None:
    weigh, source = split_weights(five, weekly)
    assert source is SpendSource.PRIOR
    assert weigh(OPUS, T) == weighted_tokens(OPUS, T)


def test_run_spend_with_a_trusted_fit_ignores_the_reading() -> None:
    own, others = [(OPUS, T), (HAIKU, T)], [(OPUS, T)]
    for rise in (None, 0.0, 40.0):
        spend = run_spend(make_fit(FIVE_HOUR), own, others, rise)
        assert spend == RunSpend(pytest.approx(3.0), SpendSource.FIT)


@pytest.mark.parametrize("fit", [None, make_fit(FIVE_HOUR, low_confidence=True)])
def test_run_spend_without_a_trusted_fit_shares_the_rise_by_price(fit: CostModelFit | None) -> None:
    assert run_spend(fit, [(OPUS, T)], [(HAIKU, T)], 12.0) == RunSpend(pytest.approx(10.0), SpendSource.PRIOR)
    assert run_spend(fit, [(OPUS, T)], [], 12.0) == RunSpend(pytest.approx(12.0), SpendSource.PRIOR)
    assert run_spend(fit, [(OPUS, T)], [], None) is None


@pytest.mark.parametrize("fit", [None, make_fit(FIVE_HOUR)])
def test_run_without_tokens_gets_the_whole_rise(fit: CostModelFit | None) -> None:
    assert run_spend(fit, [], [(OPUS, T)], 4.0) == RunSpend(4.0, SpendSource.READING)
    assert run_spend(fit, [], [], None) is None


def _event(key: str, model: str, minutes: int, run: str | None = None) -> UsageEvent:
    return UsageEvent(
        message_id=key,
        ts=T0 - timedelta(minutes=minutes),
        source=UsageSourceKind.AGENT if run else UsageSourceKind.CC_LOG,
        session_id="s",
        model=model,
        tokens=T,
        is_agent=run is not None,
        run_id=run,
    )


def test_usage_queries_tell_the_run_from_everyone_else(sm: sessionmaker[Session]) -> None:
    with sm.begin() as s:
        insert_events(
            s,
            [
                _event("own", OPUS, 5, "r1"),
                _event("user", HAIKU, 5),
                _event("other-run", OPUS, 0, "r2"),
                _event("at-start", HAIKU, 10),  # already in the first reading
            ],
        )
    with sm() as s:
        assert run_usage(s, "r1") == [(OPUS, T)]
        assert sorted(other_usage(s, "r1", T0 - timedelta(minutes=10), T0)) == [(HAIKU, T), (OPUS, T)]


@pytest.mark.parametrize(
    ("five_low", "weekly_low", "agent"),
    [(False, False, 12 * 2 / 3), (True, False, 10), (False, True, 10)],
)
def test_split_and_series_follow_the_fits(
    sm: sessionmaker[Session], paths: Paths, clock: FakeClock, five_low: bool, weekly_low: bool, agent: float
) -> None:
    """12% of the week by one haiku message of the user and one opus message of an agent."""
    now = clock.now()
    reading = LimitReading(
        ts=now,
        bucket=SEVEN_DAY,
        used_pct=12,
        resets_at=now + timedelta(days=3),
        source=ReadingSource.PROBE,
    )
    code = SurfaceShare(key="claude_code", display_name="Claude Code", pct_of_limit=12)
    with sm.begin() as s:
        insert_events(s, [_event("user", HAIKU, 90), _event("agent", OPUS, 90, "r1")])
        insert_snapshot(
            s, UsageSnapshot(ts=now, subscription_type="max", readings=[reading], weekly_breakdown=[code])
        )
        save_cost_model(s, make_fit(FIVE_HOUR, five_low))
        save_cost_model(s, make_fit(SEVEN_DAY, weekly_low))
    collector = Collector(sm, paths, Settings(), clock, EventBus())
    split = collector.week_split()
    assert split is not None
    assert (split.agent, split.manual) == (pytest.approx(agent), pytest.approx(12 - agent))
    for series in (collector.week_series(), collector.split_history()):
        assert sum(p.agent for p in series) == pytest.approx(agent)
        assert sum(p.manual for p in series) == pytest.approx(12 - agent)
