"""The session in progress (ADR 0046): the user's pace, and the floor it puts under the forecast."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from hypothesis import given
from hypothesis import strategies as st

from surplus.predictor.baseline import SLOT, SlotBasis, SlotForecast, SlotObservation, slot_floor
from surplus.predictor.session import SESSION_HORIZON, session_pace, with_session

NOW = datetime(2026, 11, 26, 9, 7, tzinfo=UTC)
FIRST = slot_floor(NOW)


def ago(slots: int, pct: float) -> SlotObservation:
    return SlotObservation(FIRST - slots * SLOT, pct)


def forecast(p90s: list[float]) -> list[SlotForecast]:
    return [
        SlotForecast(FIRST + i * SLOT, "five_hour", 0.0, p, SlotBasis.HISTORY) for i, p in enumerate(p90s)
    ]


def test_pace_is_the_mean_of_the_last_hours_busy_slots() -> None:
    assert session_pace([], NOW) == 0
    assert session_pace([ago(k, 0.0) for k in range(1, 5)], NOW) == 0
    assert session_pace([ago(k, 2.0) for k in range(1, 5)], NOW) == 2
    # A session that just began: the idle slots before it do not dilute its pace.
    assert session_pace([ago(3, 0.0), ago(2, 1.0), ago(1, 3.0)], NOW) == 2


def test_pace_ignores_older_slots_and_the_running_one() -> None:
    assert session_pace([ago(5, 9.0), ago(4, 1.0), ago(0, 9.0)], NOW) == 1


def test_the_floor_covers_the_horizon_and_nothing_else() -> None:
    n = int(SESSION_HORIZON / SLOT)
    out = with_session(forecast([0.0, 5.0] + [0.0] * n), NOW, 2.0)
    assert [f.p90_pct for f in out] == [2.0, 5.0] + [2.0] * (n - 2) + [0.0, 0.0]
    assert with_session(forecast([1.0]), NOW, 0.0) == forecast([1.0])


@pytest.mark.parametrize("pace", [-1.0, float("nan"), float("inf")])
def test_a_nonsense_pace_is_refused(pace: float) -> None:
    with pytest.raises(ValueError, match="pace"):
        with_session(forecast([1.0]), NOW, pace)


@given(
    p90s=st.lists(st.floats(0, 10), max_size=30),
    pace=st.floats(0, 10),
    minutes=st.integers(0, 600),
)
def test_it_never_lowers_a_forecast(p90s: list[float], pace: float, minutes: int) -> None:
    before = forecast(p90s)
    after = with_session(before, NOW + timedelta(minutes=minutes), pace)
    assert [f.slot_start for f in after] == [f.slot_start for f in before]
    assert all(b.p90_pct >= a.p90_pct for a, b in zip(before, after, strict=True))
