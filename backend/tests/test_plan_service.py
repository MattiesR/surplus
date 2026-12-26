"""The live plan: inputs gathered from the store, the pure planner, and the /api/plan endpoint."""

from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import update
from sqlalchemy.orm import Session, sessionmaker

from surplus import preferences
from surplus.api.app import create_app
from surplus.api.auth import load_or_create_token
from surplus.clock import FakeClock
from surplus.collector.service import Collector
from surplus.collector.store import insert_readings
from surplus.config import Paths, Settings
from surplus.db.models import LimitReadingRow
from surplus.domain.events import EventBus
from surplus.domain.models import FIVE_HOUR, SEVEN_DAY, LimitReading, ReadingSource
from surplus.optimizer.budget import (
    WEEKLY_PER_FIVE_PRIOR,
    weekly_per_five_from_fits,
    weekly_per_five_measured,
)
from surplus.optimizer.quiet import Holiday
from surplus.planning import LivePlan, PlanService
from surplus.predictor.activity import Activity

from conftest import T0


def test_conversion_uses_the_largest_fitted_ratio() -> None:
    c = weekly_per_five_from_fits({"opus": 2e-6, "sonnet": 1e-6}, {"opus": 2e-7, "sonnet": 3e-7}, True)
    assert c.source == "cost model" and c.weekly_per_five == pytest.approx(0.3)
    assert "sonnet" in c.reason


@pytest.mark.parametrize(
    ("five", "weekly", "trust"),
    [
        ({"opus": 1e-6}, {"opus": 1e-7}, False),
        (None, {"opus": 1e-7}, True),
        ({"opus": 1e-6}, {"sonnet": 1e-7}, True),  # no family in both
        ({"opus": 0.0}, {"opus": 1e-7}, True),
    ],
)
def test_conversion_falls_back_to_the_prior(
    five: dict[str, float] | None, weekly: dict[str, float] | None, trust: bool
) -> None:
    c = weekly_per_five_from_fits(five, weekly, trust)
    assert c.source == "prior" and c.weekly_per_five == WEEKLY_PER_FIVE_PRIOR


def test_conversion_is_clamped() -> None:
    assert weekly_per_five_from_fits({"opus": 1e-9}, {"opus": 1e-6}, True).weekly_per_five == 1.0


def _readings(sm: sessionmaker[Session], now: FakeClock, five: float = 20.0, week: float = 30.0) -> None:
    t = now.now()
    with sm.begin() as s:
        insert_readings(
            s,
            [
                LimitReading(
                    ts=t,
                    bucket=FIVE_HOUR,
                    used_pct=five,
                    resets_at=t + timedelta(hours=3),
                    source=ReadingSource.PROBE,
                ),
                LimitReading(
                    ts=t,
                    bucket=SEVEN_DAY,
                    used_pct=week,
                    resets_at=t + timedelta(days=2, hours=1),
                    source=ReadingSource.PROBE,
                ),
            ],
        )


def _service(sm: sessionmaker[Session], paths: Paths, clock: FakeClock) -> PlanService:
    return PlanService(sm, clock, Collector(sm, paths, Settings(), clock, EventBus()))


def test_measured_conversion_needs_enough_rises_and_is_clamped() -> None:
    """ADR 0025: 700 pp of 5-hour rises that came with 98 pp of weekly rises give 0.14."""
    assert weekly_per_five_measured([(100.0, 14.0)]) is None  # not enough yet
    m = weekly_per_five_measured([(700.0, 98.0)])
    assert m is not None and m.source == "measured" and m.weekly_per_five == pytest.approx(0.14)
    assert "98 pp" in m.reason
    assert weekly_per_five_measured([(200.0, 0.0)]) is None
    hi = weekly_per_five_measured([(200.0, 900.0)])
    assert hi is not None and hi.weekly_per_five == 1.0


def test_the_plan_uses_the_measured_conversion(
    sm: sessionmaker[Session], paths: Paths, clock: FakeClock
) -> None:
    """Paired readings of both buckets over a few hours: 200 pp of the 5-hour window cost 28 pp of the week."""
    t = clock.now() - timedelta(hours=20)
    rows = []
    for k in range(21):  # four 5-hour windows, 10 pp a reading in each
        at = t + timedelta(hours=k)
        window = k // 5
        rows += [
            LimitReading(
                ts=at,
                bucket=FIVE_HOUR,
                used_pct=10.0 * (k % 5),
                resets_at=t + timedelta(hours=5 * (window + 1)),
                source=ReadingSource.PROBE,
            ),
            LimitReading(
                ts=at,
                bucket=SEVEN_DAY,
                used_pct=1.4 * k,
                resets_at=t + timedelta(days=3),
                source=ReadingSource.PROBE,
            ),
        ]
    with sm.begin() as s:
        insert_readings(s, rows)
    _readings(sm, clock, five=40.0, week=29.0)
    live = _service(sm, paths, clock).current()
    assert live.conversion is not None and live.conversion.source == "measured"
    assert live.conversion.weekly_per_five == pytest.approx(0.14)
    assert live.plan is not None and live.plan.weekly_per_five == pytest.approx(0.14)


def test_no_plan_without_reset_times(sm: sessionmaker[Session], paths: Paths, clock: FakeClock) -> None:
    live = _service(sm, paths, clock).current()
    assert live.plan is None and live.unavailable and "reset time" in live.unavailable


def test_plan_from_live_readings(sm: sessionmaker[Session], paths: Paths, clock: FakeClock) -> None:
    _readings(sm, clock)
    live = _service(sm, paths, clock).current()
    p = live.plan
    assert p is not None and live.unavailable is None
    # Windows: the current one ends at the reported reset, then every 5 h until the weekly reset.
    assert p.windows[0].current and p.windows[0].end == T0 + timedelta(hours=3)
    assert p.windows[1].start == T0 + timedelta(hours=3)
    assert p.windows[-1].end == T0 + timedelta(days=2, hours=1)
    assert all(0 <= w.allocation <= w.capacity + 1e-9 for w in p.windows)
    # No history: cold start with the no-data prior, low confidence, the conversion prior.
    assert live.conversion is not None and live.conversion.source == "prior"
    assert live.confidence is not None and live.confidence.value < 0.5
    assert len(live.forecast) == 4 * 49


def test_an_active_user_leaves_the_window_plan_to_running_agents(
    sm: sessionmaker[Session], paths: Paths, clock: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR 0038: activity gives new runs no room, but runs already going are planned with the normal reserve."""
    _readings(sm, clock)
    with sm.begin() as s:  # the week ends with this short window: its surplus belongs here
        s.execute(update(LimitReadingRow).values(resets_at=clock.now() + timedelta(minutes=45)))
    svc = _service(sm, paths, clock)
    idle = svc.current().plan
    monkeypatch.setattr(svc.collector, "activity", lambda: Activity(True, "a question", clock.now()))
    held, running = svc.current().plan, svc.current(agents_running=True).plan
    assert idle is not None and held is not None and running is not None
    assert held.allowed_now == 0
    assert running.allowed_now == pytest.approx(idle.allowed_now) and running.allowed_now > 0


def test_the_pace_of_a_session_reaches_the_planner(
    sm: sessionmaker[Session], paths: Paths, clock: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR 0046: the readings of the last hour show 3 pp per 15 min that no agent explains. That pace is used
    while the user is active, and forgotten once they are not."""
    rows = [
        LimitReading(
            ts=clock.now() - timedelta(minutes=15 * k),
            bucket=FIVE_HOUR,
            used_pct=20.0 - 3.0 * k,
            resets_at=clock.now() + timedelta(hours=3),
            source=ReadingSource.PROBE,
        )
        for k in range(1, 5)
    ]
    with sm.begin() as s:
        insert_readings(s, rows)
    _readings(sm, clock)
    svc = _service(sm, paths, clock)
    active = svc.current(agents_running=True)
    assert active.user_active and active.plan is not None
    assert any("your pace of 3.0 pp" in r for r in active.plan.weekly.reasons)
    monkeypatch.setattr(svc.collector, "activity", lambda: Activity(False, None, None))
    idle = svc.current().plan
    assert idle is not None and not any("your pace" in r for r in idle.weekly.reasons)


def test_the_plan_reads_quiet_hours_and_holidays(
    sm: sessionmaker[Session], paths: Paths, clock: FakeClock
) -> None:
    """ADR 0043: the stored modes reach the planner, in the user's time zone; a holiday that allows runs
    lifts quiet hours, one that blocks them closes every window."""
    _readings(sm, clock)
    svc = PlanService(sm, clock, Collector(sm, paths, Settings(timezone="Asia/Tokyo"), clock, EventBus()))
    base = svc.current().plan
    assert base is not None and all(w.open_share == 1 for w in base.windows)
    local = clock.now().astimezone(ZoneInfo("Asia/Tokyo"))
    with sm.begin() as s:
        preferences.set_quiet_hours(s, f"mon-sun {local.hour}:00-{local.hour + 1}:00")
    quiet = svc.current().plan
    assert quiet is not None and quiet.blocked_now == "quiet hours" and quiet.allowed_now == 0
    assert 0 < quiet.windows[0].open_share < 1
    span = timedelta(days=9)
    with sm.begin() as s:
        preferences.set_holiday(s, Holiday(clock.now() - span, clock.now() + span, allow_runs=True))
    allowed = svc.current().plan
    assert allowed is not None and allowed.blocked_now is None
    assert allowed.allowed_now == pytest.approx(base.allowed_now)
    with sm.begin() as s:
        preferences.set_holiday(s, Holiday(clock.now() - span, clock.now() + span, allow_runs=False))
    away = svc.current().plan
    assert away is not None and away.blocked_now == "holiday mode" and away.planned_weekly == 0


def test_the_sweep_start_does_not_move_while_the_week_runs_out(
    sm: sessionmaker[Session], paths: Paths, clock: FakeClock
) -> None:
    """ADR 0047: closed time already past counts too, so every plan of the week finds the same sweep start."""
    _readings(sm, clock)  # the weekly reset is Fri 21:00 UTC, 49 h from now
    svc = PlanService(sm, clock, Collector(sm, paths, Settings(timezone="UTC"), clock, EventBus()))
    with sm.begin() as s:
        preferences.set_weekly_target(s, 100)
    usual = svc.current().plan
    assert usual is not None and usual.sweep == timedelta(hours=48) and usual.weekly.cap == 90
    with sm.begin() as s:
        preferences.set_quiet_hours(s, "thu 0-24; fri 0-24")  # 45 of the last 48 h
    early = svc.current().plan
    assert early is not None and early.sweep == timedelta(hours=65) and early.weekly.cap == 100
    clock.advance(timedelta(hours=30))
    later = svc.current().plan
    assert later is not None and later.sweep == early.sweep
    assert later.weekly.reserve < early.weekly.reserve


def test_plan_resyncs_when_claude_moves_the_reset(
    sm: sessionmaker[Session], paths: Paths, clock: FakeClock
) -> None:
    svc = _service(sm, paths, clock)
    _readings(sm, clock)
    assert svc.current().drift is None
    clock.advance(timedelta(minutes=15))
    with sm.begin() as s:
        insert_readings(
            s,
            [
                LimitReading(
                    ts=clock.now(),
                    bucket=FIVE_HOUR,
                    used_pct=25,
                    resets_at=T0 + timedelta(hours=3, minutes=20),
                    source=ReadingSource.PROBE,
                )
            ],
        )
    live = svc.current()
    assert live.drift == timedelta(minutes=20)
    assert live.plan is not None and live.plan.windows[0].end == T0 + timedelta(hours=3, minutes=20)


def test_plan_endpoint(paths: Paths, clock: FakeClock) -> None:
    app = create_app(paths, Settings(), clock, background=False)
    with TestClient(app, base_url="http://127.0.0.1:8765") as c:
        token = load_or_create_token(paths.api_token_file)
        h = {"Authorization": f"Bearer {token}"}
        empty = c.get("/api/plan", headers=h).json()
        assert empty["available"] is False and empty["windows"] == []
        _readings(app.state.collector.sm, clock)
        body = c.get("/api/plan", headers=h).json()
        c.put("/api/control/quiet-hours", json={"spec": "mon-sun 0-24"}, headers=h)
        closed = c.get("/api/plan", headers=h).json()
    assert body["available"] and body["windows"][0]["current"] and body["weekly"]["reasons"]
    assert body["conversion_source"] == "prior" and len(body["forecast"]) > 0
    assert body["blocked_now"] is None and body["windows"][0]["open_share"] == 1
    assert closed["blocked_now"] == "quiet hours" and closed["allowed_now"] == 0
    assert all(w["open_share"] == 0 and w["allocation"] == 0 for w in closed["windows"])


def test_plans_asked_for_together_are_made_one_at_a_time_and_shared(
    sm: sessionmaker[Session], paths: Paths, clock: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    svc = PlanService(sm, clock, Collector(sm, paths, Settings(), clock, EventBus()))
    began, go, made = threading.Event(), threading.Event(), []

    def slow(agents_running: bool) -> LivePlan:
        made.append(agents_running)
        began.set()
        assert go.wait(10)
        return LivePlan(None, f"plan {len(made)}")

    monkeypatch.setattr(svc, "_compute", slow)
    with ThreadPoolExecutor(6) as pool:
        first = pool.submit(svc.current)
        assert began.wait(10)
        late = [pool.submit(svc.current) for _ in range(4)]
        other = pool.submit(svc.current, True)
        time.sleep(0.2)  # all of them wait for their turn now
        assert made == [False]
        go.set()
        assert first.result(10).unavailable == "plan 1"
        # Never the one that had begun before they asked, and one for all of them.
        assert len({r.result(10).unavailable for r in late}) == 1 and late[0].result() != first.result()
        assert other.result(10) not in (first.result(), late[0].result())  # another question
    assert sorted(made) == [False, False, True]
    svc.current()
    assert len(made) == 4  # asked later: made again
