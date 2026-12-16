"""Per-slot user usage from readings + costed events (ADR 0011)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from surplus.domain.models import LimitReading, ReadingSource
from surplus.predictor.observations import CostedEvent, paired_rises, user_slot_observations

T = datetime(2026, 11, 23, 9, 0, tzinfo=UTC)  # a Monday, on a slot boundary
RESET = T + timedelta(hours=3)


def reading(
    minutes: float, pct: float, reset: datetime | None = RESET, source: ReadingSource = ReadingSource.PROBE
) -> LimitReading:
    return LimitReading(
        ts=T + timedelta(minutes=minutes), bucket="five_hour", used_pct=pct, resets_at=reset, source=source
    )


def ev(minutes: float, pct: float | None, agent: bool = False) -> CostedEvent:
    return CostedEvent(T + timedelta(minutes=minutes), pct, agent)


NOW = T + timedelta(hours=2)


def as_dict(obs: list) -> dict[int, float]:  # type: ignore[type-arg]
    return {int((o.slot_start - T) / timedelta(minutes=15)): round(o.manual_pct, 6) for o in obs}


def test_manual_events_land_in_their_slots_and_quiet_slots_are_zero() -> None:
    obs = user_slot_observations("five_hour", [reading(0, 10), reading(60, 13)], [ev(5, 1), ev(40, 2)], NOW)
    assert as_dict(obs) == {0: 1.0, 1: 0.0, 2: 2.0, 3: 0.0}


def test_agent_spend_is_not_user_usage_but_explains_the_rise() -> None:
    obs = user_slot_observations(
        "five_hour", [reading(0, 10), reading(30, 15)], [ev(5, 1), ev(20, 4, agent=True)], NOW
    )
    assert as_dict(obs) == {0: 1.0, 1: 0.0}


def test_unexplained_rise_is_spread_as_invisible_user_usage() -> None:
    obs = user_slot_observations("five_hour", [reading(0, 10), reading(30, 14)], [ev(5, 1)], NOW)
    # 3 pp invisible over two slots
    assert as_dict(obs) == {0: pytest.approx(2.5), 1: pytest.approx(1.5)}


def test_without_a_cost_model_the_whole_rise_counts_as_the_user() -> None:
    obs = user_slot_observations(
        "five_hour", [reading(0, 10), reading(30, 16)], [ev(5, None, agent=True)], NOW
    )
    assert sum(o.manual_pct for o in obs) == pytest.approx(6.0)


def test_the_user_never_gets_more_than_the_rise() -> None:
    """ADR 0025: a cost model that over-estimates the events cannot make the user use more than the bucket
    rose. Here the estimates add up to 8 pp for a 4 pp rise: everything is scaled by a half."""
    obs = user_slot_observations(
        "five_hour", [reading(0, 10), reading(30, 14)], [ev(5, 4), ev(20, 2), ev(25, 2, agent=True)], NOW
    )
    assert as_dict(obs) == {0: pytest.approx(2.0), 1: pytest.approx(1.0)}
    assert sum(o.manual_pct for o in obs) <= 4.0


def test_an_unexplained_rise_during_an_agent_run_is_split_by_the_estimates() -> None:
    """1 pp manual + 3 pp agent explain 4 of an 8 pp rise: the other 4 go a quarter to the user (the agent
    was most likely under-estimated), not all of it."""
    obs = user_slot_observations(
        "five_hour", [reading(0, 10), reading(30, 18)], [ev(5, 1), ev(20, 3, agent=True)], NOW
    )
    assert sum(o.manual_pct for o in obs) == pytest.approx(1 + 4 * 0.25)
    # Without an agent in the interval the whole unexplained rest stays the user's (the safe side).
    alone = user_slot_observations("five_hour", [reading(0, 10), reading(30, 18)], [ev(5, 1)], NOW)
    assert sum(o.manual_pct for o in alone) == pytest.approx(8.0)


def test_a_week_of_observations_never_exceeds_the_bucket() -> None:
    """The regression behind ADR 0025: 2 pp estimated per event, 1 pp real, over a whole week."""
    readings, events = [], []
    for k in range(7 * 24):
        readings.append(reading(60 * k, min(100.0, k * 0.5), reset=T + timedelta(weeks=1)))
        events.append(ev(60 * k + 30, 2.0))
    now = T + timedelta(weeks=1)
    obs = user_slot_observations("five_hour", readings, events, now)
    assert sum(o.manual_pct for o in obs) <= readings[-1].used_pct - readings[0].used_pct + 1e-9


def test_paired_rises_match_both_buckets_in_the_same_window() -> None:
    week_reset = T + timedelta(days=3)

    def wk(minutes: float, pct: float, reset: datetime = week_reset) -> LimitReading:
        return LimitReading(
            ts=T + timedelta(minutes=minutes),
            bucket="seven_day",
            used_pct=pct,
            resets_at=reset,
            source=ReadingSource.PROBE,
        )

    five = [reading(0, 10), reading(15, 20), reading(30, 30), reading(45, 31)]
    weekly = [wk(0, 50), wk(15, 51), wk(29, 53), wk(45, 53, reset=week_reset + timedelta(weeks=1))]
    # 0->15: +10 / +1; 15->30: +10 / +2 (the weekly reading 1 min earlier counts); 30->45: the week reset.
    assert paired_rises(five, weekly) == [(10.0, 1.0), (10.0, 2.0)]
    assert paired_rises(five, []) == []


def test_gaps_resets_and_manual_readings_leave_slots_unobserved() -> None:
    readings = [
        reading(0, 10),
        reading(30, 12),
        reading(45, 1, reset=RESET + timedelta(hours=5)),  # a reset happened in between
        reading(60, 20, reset=None, source=ReadingSource.MANUAL),  # manual: no reset known
    ]
    obs = user_slot_observations("five_hour", readings, [], NOW)
    assert sorted(as_dict(obs)) == [0, 1]
    far = [reading(0, 10), reading(7 * 60, 30)]  # more than 6 h apart
    assert user_slot_observations("five_hour", far, [], T + timedelta(hours=8)) == []


def test_running_and_half_covered_slots_are_left_out() -> None:
    obs = user_slot_observations(
        "five_hour", [reading(0, 10), reading(20, 11)], [], T + timedelta(minutes=25)
    )
    # slot 0 is completed and covered; slot 1 (15-30) is still running and only a third covered
    assert sorted(as_dict(obs)) == [0]


def test_other_buckets_are_ignored() -> None:
    weekly = LimitReading(ts=T, bucket="seven_day", used_pct=5, resets_at=RESET, source=ReadingSource.PROBE)
    assert user_slot_observations("five_hour", [weekly], [], NOW) == []


def test_timezone_resolution(monkeypatch: pytest.MonkeyPatch) -> None:
    from zoneinfo import ZoneInfo

    from surplus.config import resolve_timezone

    assert resolve_timezone("Europe/Brussels") == ZoneInfo("Europe/Brussels")
    monkeypatch.setenv("TZ", "America/New_York")
    assert resolve_timezone("") == ZoneInfo("America/New_York")
    assert resolve_timezone("Not/AZone") == ZoneInfo("America/New_York")  # bad name: fall through
