"""Whole-week stretches and log backfill (ADR 0022)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from surplus.clock import FakeClock
from surplus.predictor.baseline import SLOT, SlotObservation, fit_baseline
from surplus.predictor.observations import CostedEvent, estimated_slot_observations
from surplus.predictor.span import UsageHistory, span_need

T = datetime(2026, 11, 2, 0, 0, tzinfo=UTC)  # a Monday


def week_of(week: int, busy: dict[int, float]) -> list[SlotObservation]:
    """One fully observed week (`week` weeks after T): `busy` maps slot index → usage."""
    start = T + timedelta(weeks=week)
    return [SlotObservation(start + i * SLOT, busy.get(i, 0.0)) for i in range(672)]


def test_past_spans_and_need() -> None:
    # Three weeks, each bursting at a different time: per-slot maxima would add up to 30, no week used more than 10.
    obs = week_of(0, {10: 10}) + week_of(1, {300: 10}) + week_of(2, {600: 6})
    h = UsageHistory.build(obs)
    now = T + timedelta(weeks=3)
    spans = h.past_spans(now, now + timedelta(weeks=1))
    assert spans == [6, 10, 10]  # k = 1, 2, 3; weeks 4..8 are not observed
    assert span_need(spans) == 10
    assert span_need([5.0]) is None  # one week is not enough
    assert span_need([float(v) for v in range(1, 21)]) == 18  # P90 from ten weeks on


def test_partly_observed_weeks_do_not_count() -> None:
    obs = week_of(0, {}) + [o for o in week_of(1, {5: 3}) if o.slot_start < T + timedelta(weeks=1, days=3)]
    h = UsageHistory.build(obs)
    now = T + timedelta(weeks=2)
    assert h.past_spans(now, now + timedelta(days=7)) == [0.0]  # week 1 is under 90% observed


def test_backfill_fills_unmeasured_slots_from_the_logs() -> None:
    now = T + timedelta(hours=2)
    events = [
        CostedEvent(T + timedelta(minutes=5), 1.0, False),
        CostedEvent(T + timedelta(minutes=7), 0.5, False),
        CostedEvent(T + timedelta(minutes=20), 9.0, True),  # an agent: not the user
        CostedEvent(T + timedelta(minutes=95), 2.0, False),  # in a measured slot: left to the readings
    ]
    measured = [T + timedelta(minutes=90)]
    out = estimated_slot_observations(events, measured, T, now)
    assert len(out) == 7 and all(o.estimated for o in out)
    by = {int((o.slot_start - T) / SLOT): o.manual_pct for o in out}
    assert by[0] == 1.5 and by[1] == 0.0 and 6 not in by
    assert estimated_slot_observations([CostedEvent(T, None, False)], [], T, now) == []  # no guessing 0


def test_estimated_history_ends_cold_start_but_counts_half_for_confidence() -> None:
    obs = [SlotObservation(T + i * SLOT, 0.1, estimated=True) for i in range(672 * 3)]
    m = fit_baseline("seven_day", obs, FakeClock(T + timedelta(weeks=3)))
    assert not m.cold_start
    assert m.history_days == 21 and m.estimated_days == 21 and m.confidence_days == 10.5


def test_span_need_quantiles_for_the_forecast_risk() -> None:
    """ADR 0025: the user's own weeks on this machine; cautious = busiest, balanced = P75, aggressive = median."""
    from surplus.preferences import RISK_QUANTILE

    weeks = [29.1, 36.1, 18.9, 26.4, 49.6, 48.5, 99.3]
    assert span_need(weeks, quantile=RISK_QUANTILE["cautious"]) == 99.3
    assert span_need(weeks, quantile=RISK_QUANTILE["balanced"]) == 49.6  # 6th of 7
    assert span_need(weeks, quantile=RISK_QUANTILE["aggressive"]) == 36.1  # 4th of 7
    assert span_need([10.0], quantile=0.5) is None  # still needs two weeks
