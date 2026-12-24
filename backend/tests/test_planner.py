"""Budget (plan §7.1) and window planner (§7.2): unit cases plus the hypothesis safety property."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from surplus.optimizer.budget import (
    TARGET_SWEEP_FLOOR,
    BudgetConfig,
    WeeklyBudget,
    sweep_factor,
    weekly_budget,
    weekly_cap,
    window_capacity,
    window_reserve,
)
from surplus.optimizer.planner import PlanInputs, anchor_drift, plan, sweep_length, window_bounds
from surplus.optimizer.quiet import BlockedSpan
from surplus.predictor.baseline import SLOT, SlotBasis, SlotForecast, slot_floor

NOW = datetime(2026, 11, 26, 9, 7, tzinfo=UTC)
EPS = 1e-6


def flat(bucket: str, start: datetime, end: datetime, per_slot: float) -> list[SlotForecast]:
    out, cur = [], slot_floor(start)
    while cur < end:
        out.append(SlotForecast(cur, bucket, per_slot, per_slot, SlotBasis.HISTORY))
        cur += SLOT
    return out


def inputs(**kw: object) -> PlanInputs:
    weekly_reset = kw.pop("weekly_reset", NOW + timedelta(days=3))
    assert isinstance(weekly_reset, datetime)
    base: dict[str, object] = {
        "now": NOW,
        "five_reset": NOW + timedelta(hours=2),
        "weekly_reset": weekly_reset,
        "five_used": 10.0,
        "weekly_used": 20.0,
        "five_forecast": flat("five_hour", NOW, weekly_reset, 0.0),
        "weekly_forecast": flat("seven_day", NOW, weekly_reset, 0.0),
        "confidence": 1.0,
        "user_active": False,
        "weekly_per_five": 0.2,
    }
    base.update(kw)
    return PlanInputs(**base)  # type: ignore[arg-type]


# ----------------------------------------------------------------------------------------- budget


def test_weekly_budget_formula_and_confidence() -> None:
    cfg = BudgetConfig()
    b = weekly_budget(20, 30, 1.0, timedelta(days=3), cfg)
    assert (b.free, b.reserve, b.surplus) == (80, 10, 40)
    assert weekly_budget(20, 30, 0.0, timedelta(days=3), cfg).reserve == 20  # low confidence doubles it
    capped = weekly_budget(20, 30, 1.0, timedelta(days=3), BudgetConfig(max_weekly_pct=60))
    assert capped.surplus == 10 and any("hard stop" in r for r in capped.reasons)


def test_sweep_shrinks_the_reserve_step_by_step() -> None:
    cfg = BudgetConfig()
    assert sweep_factor(timedelta(hours=50), cfg) == 1
    assert sweep_factor(timedelta(hours=24), cfg) == pytest.approx(0.5)
    assert sweep_factor(timedelta(hours=23, minutes=10), cfg) == pytest.approx(0.5)  # hourly steps
    assert sweep_factor(timedelta(minutes=5), cfg) == cfg.sweep_floor


def test_weekly_target_up_to_90_is_the_hard_stop_all_week() -> None:
    cfg = BudgetConfig.for_target(85)
    assert weekly_cap(timedelta(days=5), cfg) == 85 and weekly_cap(timedelta(hours=1), cfg) == 85
    assert BudgetConfig.for_target(90) == BudgetConfig()


def test_weekly_target_above_90_only_in_the_sweep() -> None:
    """ADR 0021: 90 until 48 h before the reset, then the target; the reserve shrinks further but not to 0."""
    cfg = BudgetConfig.for_target(100)
    assert weekly_cap(timedelta(hours=49), cfg) == 90
    assert weekly_cap(timedelta(hours=47), cfg) == 100
    early = weekly_budget(80, 0, 1.0, timedelta(days=3), cfg)
    assert early.cap == 90 and early.surplus == 10
    late = weekly_budget(80, 0, 1.0, timedelta(minutes=30), cfg)
    assert late.cap == 100 and late.reserve == pytest.approx(10 * TARGET_SWEEP_FLOOR)
    assert late.surplus == pytest.approx(20 - 10 * TARGET_SWEEP_FLOOR)
    assert weekly_budget(80, 0, 1.0, timedelta(minutes=30), BudgetConfig()).surplus == 10  # the 90 stop binds


@pytest.mark.parametrize("bad", [49.0, 100.5])
def test_weekly_target_bounds(bad: float) -> None:
    with pytest.raises(ValueError, match="weekly target"):
        BudgetConfig.for_target(bad)
    with pytest.raises(ValueError, match="final_weekly_pct"):
        BudgetConfig(max_weekly_pct=90, final_weekly_pct=80)


def test_weekly_need_replaces_the_inflated_slot_sum_after_the_near_term() -> None:
    """ADR 0022: the next 5 h keep their per-slot P90s, the rest comes from whole past weeks."""
    wf = flat("seven_day", NOW, NOW + timedelta(days=3), 0.5)  # 0.5 per slot = 144 ppw over three days
    base = plan(inputs(weekly_forecast=wf, weekly_used=10.0))
    assert base.weekly.manual_future > 100 and base.weekly.surplus == 0
    p = plan(inputs(weekly_forecast=wf, weekly_used=10.0, weekly_need=20.0))
    # 5 h = 20 slots of 0.5, plus the slot already running at 9:07
    assert 0.5 * 20 + 20 <= p.weekly.manual_future <= 0.5 * 21 + 20
    assert p.weekly.surplus > 0
    huge = plan(inputs(weekly_forecast=wf, weekly_used=10.0, weekly_need=500.0))
    assert huge.weekly.manual_future == base.weekly.manual_future  # never above the slot sum


def test_window_capacity() -> None:
    cfg = BudgetConfig()
    assert window_capacity(10, 20, False, cfg) == 45  # 100 - 10 - 20 - 25
    assert window_capacity(10, 20, True, cfg) == 0  # user active: everything reserved
    assert window_reserve(True, cfg) == 100
    assert window_capacity(10, 0, False, BudgetConfig(base_window_reserve=0)) == 75  # the 85% hard stop
    assert window_capacity(80, 30, False, cfg) == 0


# ----------------------------------------------------------------------------------------- planner


def test_windows_are_projected_from_the_reported_reset() -> None:
    b = window_bounds(NOW, NOW - timedelta(hours=3), NOW + timedelta(hours=12))
    # the reported reset lies in the past: next boundary = reset + 5 h = NOW + 2 h
    assert [e - s for s, e in b] == [timedelta(hours=2), timedelta(hours=5), timedelta(hours=5)]
    assert b[-1][1] == NOW + timedelta(hours=12)


def test_surplus_is_back_loaded_and_allowed_now_is_the_current_share() -> None:
    p = plan(inputs())
    allocs = [w.allocation for w in p.windows]
    assert allocs == sorted(allocs)  # equal capacity: later windows get more
    assert p.allowed_now == allocs[0] > 0
    assert p.planned_weekly == pytest.approx(p.weekly.surplus)


def test_busy_windows_get_nothing_and_their_share_spills_over() -> None:
    reset = NOW + timedelta(hours=12)
    five = flat("five_hour", NOW, reset, 0.0)
    busy = [
        SlotForecast(f.slot_start, f.bucket, 10, 10, f.basis)
        if NOW + timedelta(hours=2) <= f.slot_start < NOW + timedelta(hours=7)
        else f
        for f in five
    ]
    p = plan(inputs(weekly_reset=reset, five_forecast=busy))
    assert p.windows[1].capacity == 0 and p.windows[1].allocation == 0
    assert "predicted busy" in p.windows[1].reason


def test_user_active_blocks_the_current_window_only() -> None:
    p = plan(inputs(user_active=True))
    assert p.allowed_now == 0 and "active" in p.windows[0].reason
    assert sum(w.allocation for w in p.windows[1:]) > 0


def test_sharing_while_active_keeps_the_normal_reserve() -> None:
    """ADR 0024: the user lets agents run while they work; the current window keeps the base reserve, and the
    user's P90 is still set aside."""
    cfg = BudgetConfig().sharing_while_active()
    assert cfg.active_window_reserve == cfg.base_window_reserve
    shared = plan(inputs(user_active=True, config=cfg))
    idle = plan(inputs(config=cfg))
    assert shared.allowed_now > 0 and shared.allowed_now == pytest.approx(idle.allowed_now)
    assert "agents share the window" in shared.windows[0].reason
    assert "agents share" not in idle.windows[0].reason


def test_the_plan_says_when_the_windows_left_cannot_take_the_week() -> None:
    """ADR 0025: 30 pp of the week left in 2 windows that can take 60 pp5 each at 0.138 ppw per pp5."""
    reset = NOW + timedelta(hours=7)
    p = plan(inputs(weekly_reset=reset, weekly_used=60, weekly_per_five=0.138))
    lost = p.weekly.surplus - p.planned_weekly
    assert lost > 0.5
    assert any("will go unused" in r for r in p.weekly.reasons)
    assert all(w.allocation == pytest.approx(w.capacity) for w in p.windows)  # every window is full


def quiet(start_h: float, end_h: float, why: str = "quiet hours") -> BlockedSpan:
    return BlockedSpan(NOW + timedelta(hours=start_h), NOW + timedelta(hours=end_h), why)


def test_a_closed_window_gets_nothing_and_its_room_goes_to_the_open_ones() -> None:
    """ADR 0043. Windows from NOW: 0-2 h, 2-7 h, 7-12 h; the middle one lies inside quiet hours."""
    reset = NOW + timedelta(hours=12)
    kw = {"weekly_reset": reset, "weekly_used": 72.0}  # a small surplus: the windows could take more
    base, p = plan(inputs(**kw)), plan(inputs(**kw, blocked=[quiet(2, 7)]))
    assert [w.open_share for w in p.windows] == [1, 0, 1]
    assert p.windows[1].capacity == 0 and p.windows[1].allocation == 0
    assert p.windows[1].reason == "quiet hours: no automatic runs in this window"
    assert p.allowed_now > base.allowed_now > 0  # shifted, not lost
    assert p.windows[2].allocation > base.windows[2].allocation
    assert p.weekly.surplus == base.weekly.surplus  # the week's budget and the user's forecast do not change
    assert base.planned_weekly == pytest.approx(base.weekly.surplus)
    assert p.planned_weekly == pytest.approx(p.weekly.surplus)
    assert p.windows[1].manual_p90 == base.windows[1].manual_p90
    assert any("may work 7 of the 12 h until the weekly reset" in r for r in p.weekly.reasons)


def test_a_later_window_that_is_partly_closed_offers_its_open_share() -> None:
    base = plan(inputs(weekly_reset=NOW + timedelta(hours=12)))
    p = plan(inputs(weekly_reset=NOW + timedelta(hours=12), blocked=[quiet(6, 7), quiet(7, 11)]))
    assert p.windows[1].capacity == pytest.approx(base.windows[1].capacity * 4 / 5)
    assert p.windows[2].capacity == pytest.approx(base.windows[2].capacity / 5)
    assert "quiet hours for 1 of its 5 h" in p.windows[1].reason


def test_the_current_window_keeps_its_room_until_quiet_hours_begin() -> None:
    reset = NOW + timedelta(hours=2)
    base = plan(inputs(weekly_reset=reset))
    assert base.allowed_now > 0
    before = plan(inputs(weekly_reset=reset, blocked=[quiet(0.5, 2)]))
    assert before.blocked_now is None and before.allowed_now == pytest.approx(base.allowed_now)
    # Closed now, open for the window's last hour: the room is planned for then, and nothing is allowed now.
    during = plan(inputs(weekly_reset=reset, blocked=[quiet(0, 1)]))
    assert during.blocked_now == "quiet hours" and during.allowed_now == 0
    assert during.windows[0].capacity == pytest.approx(base.windows[0].capacity / 2)
    assert during.windows[0].allocation > 0


def test_a_holiday_until_the_reset_plans_nothing_and_says_so() -> None:
    p = plan(inputs(blocked=[quiet(0, 24 * 3, "holiday mode")]))
    assert p.allowed_now == p.planned_weekly == 0 and p.weekly.surplus > 0
    assert all(w.reason.startswith("holiday mode") for w in p.windows)
    assert any("may work 0 of the 72 h" in r for r in p.weekly.reasons)
    assert any("will go unused" in r for r in p.weekly.reasons)


def test_anchor_drift() -> None:
    p = plan(inputs())
    assert anchor_drift(p, p.anchor + timedelta(hours=5, minutes=3)) is None
    assert anchor_drift(p, p.anchor + timedelta(hours=10, minutes=20)) == timedelta(minutes=20)
    assert anchor_drift(None, p.anchor) is None
    moved = plan(inputs(five_reset=NOW + timedelta(hours=2, minutes=20)))
    assert moved.windows[0].end == NOW + timedelta(hours=2, minutes=20)  # the plan follows the new reset


# ----------------------------------------------------------------------- the early sweep (ADR 0047)

RESET = NOW + timedelta(days=5)


def closed(*spans: tuple[float, float]) -> list[BlockedSpan]:
    """Closed stretches in hours before RESET: (from, until), in time order."""
    return [
        BlockedSpan(RESET - timedelta(hours=a), RESET - timedelta(hours=b), "quiet hours") for a, b in spans
    ]


@pytest.mark.parametrize(
    ("spans", "hours"),
    [
        ([], 48),
        ([(30, 10)], 48),  # 28 of the last 48 h are open: enough
        ([(40, 12)], 48),  # exactly 20 h are open
        ([(40, 10)], 50),  # 18 h are open: 10 after it and 8 before it, so 2 more
        ([(44, 0)], 64),
        ([(60, 50), (44, 0)], 74),  # an earlier closed stretch does not count as open time either
        ([(72, 0)], 92),
        ([(80, 0)], 96),  # never more than 96 h
        ([(120, 0)], 96),
        ([(130, -10)], 96),  # goes on past the reset
        ([(120, 100)], 48),  # closed long before the end of the week: no reason to start early
    ],
)
def test_the_sweep_starts_early_enough_for_20_open_hours(
    spans: list[tuple[float, float]], hours: float
) -> None:
    assert sweep_length(RESET, closed(*spans), BudgetConfig()) == timedelta(hours=hours)


def test_an_early_sweep_raises_the_cap_and_shrinks_the_reserve_step_by_step() -> None:
    cfg = BudgetConfig.for_target(100)
    blocked = closed((44, 0))  # the sweep starts 64 h before the reset

    def at(hours: float, spans: list[BlockedSpan] = blocked) -> WeeklyBudget:
        now = RESET - timedelta(hours=hours)
        return plan(
            inputs(
                now=now,
                five_reset=now + timedelta(hours=2),
                weekly_reset=RESET,
                weekly_used=85.0,
                five_forecast=flat("five_hour", now, RESET, 0.0),
                weekly_forecast=flat("seven_day", now, RESET, 0.0),
                config=cfg,
                blocked=spans,
            )
        ).weekly

    before, early, usual = at(65), at(51), at(51, [])
    assert before.cap == usual.cap == 90 and before.reserve == usual.reserve == 10
    assert early.cap == 100 and early.reserve == pytest.approx(10 * 51 / 64)
    assert early.surplus > usual.surplus
    said = (
        "sweep started 64 h before the reset instead of 48 h: most of the last 48 h are closed (quiet hours)"
    )
    assert any(said in r for r in early.reasons)
    assert not any("instead of" in r for r in (*before.reasons, *usual.reasons))


def test_max_sweep_is_not_shorter_than_the_sweep() -> None:
    with pytest.raises(ValueError, match="max_sweep"):
        BudgetConfig(max_sweep=timedelta(hours=24))


# ----------------------------------------------------------------------------------------- property

pct = st.floats(min_value=0, max_value=100, allow_nan=False)
small = st.floats(min_value=0, max_value=3, allow_nan=False)


def test_a_session_in_progress_keeps_its_pace_free() -> None:
    """ADR 0046: 2 h before the weekly reset, a user nobody expected works at 4 pp per 15 min."""
    cfg = BudgetConfig.for_target(100).sharing_while_active()
    base = inputs(
        weekly_reset=NOW + timedelta(hours=2),
        weekly_used=94.0,
        five_used=30.0,
        weekly_per_five=0.1,
        config=cfg,
        user_active=True,
    )
    blind, aware = plan(base), plan(replace(base, session_pace=4.0))
    assert blind.weekly.surplus == pytest.approx(4.0)  # 6 free - 2 reserve: all of it for agents
    assert aware.weekly.manual_future == pytest.approx(9 * 0.4)  # the 9 slots that touch the 2 h
    assert aware.weekly.surplus == pytest.approx(0.4)
    assert aware.windows[0].manual_p90 == pytest.approx(9 * 4.0)
    assert any("your pace of 4.0 pp" in r for r in aware.weekly.reasons)
    # A pace from before the user left says nothing about now.
    gone = replace(base, user_active=False)
    assert plan(replace(gone, session_pace=4.0)) == plan(gone)


@given(
    pace=st.floats(0, 25),
    p90=st.floats(0, 5),
    need=st.none() | st.floats(0, 60),
    used=st.floats(0, 100),
    hours=st.integers(1, 7 * 24),
)
@settings(max_examples=60, deadline=None)
def test_a_session_never_adds_room_for_agents(
    pace: float, p90: float, need: float | None, used: float, hours: int
) -> None:
    reset = NOW + timedelta(hours=hours)
    base = inputs(
        weekly_reset=reset,
        weekly_used=used,
        five_forecast=flat("five_hour", NOW, reset, p90),
        weekly_forecast=flat("seven_day", NOW, reset, p90 * 0.2),
        weekly_need=need,
        user_active=True,
        config=BudgetConfig.for_target(100).sharing_while_active(),
    )
    blind, aware = plan(base), plan(replace(base, session_pace=pace))
    assert aware.weekly.surplus <= blind.weekly.surplus + EPS
    assert aware.planned_weekly <= blind.planned_weekly + EPS
    for b, a in zip(blind.windows, aware.windows, strict=True):
        assert a.capacity <= b.capacity + EPS


@settings(max_examples=150, deadline=None)
@given(
    five_used=pct,
    weekly_used=pct,
    five_profile=st.lists(small, min_size=24, max_size=24),
    weekly_profile=st.lists(st.floats(0, 0.5), min_size=24, max_size=24),
    reset_in=st.integers(1, 300),
    weekly_hours=st.integers(1, 7 * 24),
    confidence=st.floats(0, 1),
    active=st.booleans(),
    r=st.floats(0.02, 0.6),
    cap5=st.floats(50, 95),
    capw=st.floats(50, 95),
    reserve5=st.floats(0, 50),
    reservew=st.floats(0, 30),
    closed=st.lists(st.tuples(st.integers(0, 200), st.integers(1, 40)), max_size=6),
)
def test_no_plan_exceeds_a_limit_under_p90_usage(
    five_used: float,
    weekly_used: float,
    five_profile: list[float],
    weekly_profile: list[float],
    reset_in: int,
    weekly_hours: int,
    confidence: float,
    active: bool,
    r: float,
    cap5: float,
    capw: float,
    reserve5: float,
    reservew: float,
    closed: list[tuple[int, int]],
) -> None:
    weekly_reset = NOW + timedelta(hours=weekly_hours)

    def expand(bucket: str, profile: list[float]) -> list[SlotForecast]:
        out = []
        for f in flat(bucket, NOW, weekly_reset, 0.0):
            v = profile[f.slot_start.hour]
            out.append(SlotForecast(f.slot_start, bucket, v, v, f.basis))
        return out

    cfg = BudgetConfig(
        base_window_reserve=reserve5,
        base_weekly_reserve=reservew,
        max_five_hour_pct=cap5,
        max_weekly_pct=capw,
    )
    blocked, at = [], NOW  # closed stretches in quarter hours: (gap before, length)
    for gap, length in closed:
        start = at + gap * SLOT
        at = start + length * SLOT
        blocked.append(BlockedSpan(start, at, "quiet hours"))
    given = PlanInputs(
        now=NOW,
        five_reset=NOW + timedelta(minutes=reset_in),
        weekly_reset=weekly_reset,
        five_used=five_used,
        weekly_used=weekly_used,
        five_forecast=expand("five_hour", five_profile),
        weekly_forecast=expand("seven_day", weekly_profile),
        confidence=confidence,
        user_active=active,
        weekly_per_five=r,
        config=cfg,
        blocked=blocked,
    )
    p = plan(given)
    for i, w in enumerate(p.windows):
        used = five_used if i == 0 else 0.0
        assert w.allocation >= 0
        assert w.allocation <= w.capacity + EPS
        assert 0 <= w.open_share <= 1
        if any(b.start <= w.start and w.end <= b.end for b in blocked):
            assert w.allocation == 0  # no agent work is planned where none may run
        if w.allocation > 0:
            reserve = 100.0 if (active and i == 0) else reserve5
            assert used + w.manual_p90 + w.allocation <= 100 - reserve + EPS
            assert used + w.manual_p90 + w.allocation <= cap5 + EPS
    if active:
        assert p.allowed_now == 0
    if any(b.start <= NOW < b.end for b in blocked):
        assert p.allowed_now == 0
    for w, b in zip(p.windows, plan(replace(given, blocked=())).windows, strict=True):
        if w.open_share == 1:
            assert w.allocation >= b.allocation - EPS  # closed time never takes room from an open window
    total_weekly = p.planned_weekly
    assert total_weekly <= p.weekly.surplus + EPS
    if total_weekly > 0:
        mf = p.weekly.manual_future
        assert weekly_used + mf + total_weekly <= 100 - p.weekly.reserve + EPS
        assert weekly_used + mf + total_weekly <= capw + EPS
