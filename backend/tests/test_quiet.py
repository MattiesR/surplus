# ruff: noqa: F811 - the run fixtures (`env`) are imported from test_runner_service
"""Quiet hours and holiday mode (plan §7.3, ADR 0030): pure checks, guard rails, store, dispatcher, API, CLI."""

from __future__ import annotations

import asyncio
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker
from test_guard_rails import slow_agent, wait_running
from test_runner_service import Env, env, git_identity  # noqa: F401 - fixtures
from typer.testing import CliRunner

from surplus import preferences
from surplus.api.app import create_app
from surplus.api.auth import load_or_create_token
from surplus.clock import FakeClock
from surplus.collector.service import Collector
from surplus.config import Paths, Settings
from surplus.dispatcher import Dispatcher
from surplus.optimizer.guard_rails import ActiveRun, guard
from surplus.optimizer.quiet import (
    BlockedSpan,
    Holiday,
    blocked_spans,
    check_modes,
    holiday_from_dates,
    quiet_until,
)
from surplus.predictor.activity import Activity
from surplus.predictor.template import parse_working_hours
from surplus.runner.state import ExitReason

IDLE = Activity(False, None, None)
NIGHTS = parse_working_hours("mon-sun 22:00-24:00; mon-sun 00:00-07:00")
MON_23 = datetime(2026, 11, 30, 23, 10, tzinfo=UTC)  # a Monday night
MON_12 = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)
TUE_07 = datetime(2026, 12, 1, 7, 0, tzinfo=UTC)


def holiday(allow: bool) -> Holiday:
    return Holiday(datetime(2026, 11, 28, tzinfo=UTC), datetime(2026, 12, 7, tzinfo=UTC), allow)


# ------------------------------------------------------------------ pure checks


def test_quiet_hours_block_inside_and_allow_outside() -> None:
    night = check_modes(MON_23, UTC, NIGHTS, None)
    assert night.quiet_now and night.blocked is not None and "quiet hours until Tue 07:00" in night.blocked
    assert night.quiet_until == TUE_07  # the stretch spans midnight
    day = check_modes(MON_12, UTC, NIGHTS, None)
    assert not day.quiet_now and day.blocked is None and day.quiet_until is None
    assert check_modes(MON_23, UTC, None, None).blocked is None


def test_quiet_hours_use_local_time() -> None:
    berlin = ZoneInfo("Europe/Berlin")
    # 21:30 UTC is 22:30 in Berlin in winter: quiet there, not in UTC.
    t = datetime(2026, 11, 30, 21, 30, tzinfo=UTC)
    assert check_modes(t, berlin, NIGHTS, None).quiet_now
    assert not check_modes(t, UTC, NIGHTS, None).quiet_now
    assert check_modes(t, berlin, NIGHTS, None).quiet_until == datetime(2026, 12, 1, 6, 0, tzinfo=UTC)


def test_always_quiet_has_no_end() -> None:
    always = parse_working_hours("mon-sun 00:00-24:00")
    assert quiet_until(MON_12, UTC, always) is None
    state = check_modes(MON_12, UTC, always, None)
    assert state.blocked is not None and "all week" in state.blocked


def test_holiday_blocks_all_day_or_overrides_quiet_hours() -> None:
    blocked = check_modes(MON_12, UTC, None, holiday(False))
    assert blocked.holiday_now and blocked.blocked is not None and blocked.blocked.startswith("holiday mode")
    allowed = check_modes(MON_23, UTC, NIGHTS, holiday(True))
    assert allowed.holiday_now and allowed.quiet_now and allowed.blocked is None
    # Before and after the holiday, quiet hours apply again.
    after = datetime(2026, 12, 7, 23, 0, tzinfo=UTC)
    assert not check_modes(after, UTC, NIGHTS, holiday(True)).holiday_now
    assert check_modes(after, UTC, NIGHTS, holiday(True)).blocked is not None
    assert check_modes(datetime(2026, 11, 27, 12, tzinfo=UTC), UTC, None, holiday(False)).blocked is None


def test_holiday_from_dates() -> None:
    berlin = ZoneInfo("Europe/Berlin")
    h = holiday_from_dates(date(2026, 12, 20), date(2027, 1, 3), True, berlin, MON_12)
    assert h.start == datetime(2026, 12, 19, 23, tzinfo=UTC)  # local midnight
    assert h.end == datetime(2027, 1, 3, 23, tzinfo=UTC)  # the end of the last day, included
    assert h.allow_runs
    with pytest.raises(ValueError, match="end on or after"):
        holiday_from_dates(date(2026, 12, 20), date(2026, 12, 19), False, UTC, MON_12)
    with pytest.raises(ValueError, match="at most"):
        holiday_from_dates(date(2026, 12, 20), date(2027, 6, 1), False, UTC, MON_12)
    with pytest.raises(ValueError, match="already over"):
        holiday_from_dates(date(2026, 11, 1), date(2026, 11, 2), False, UTC, MON_12)


def test_blocked_spans_merge_slots_and_start_now() -> None:
    """ADR 0043: what the planner gets. From Monday 23:10 the first stretch starts now and spans midnight."""
    spans = blocked_spans(MON_23, MON_23 + timedelta(days=1), UTC, NIGHTS, None)
    assert spans == (
        BlockedSpan(MON_23, TUE_07, "quiet hours"),
        BlockedSpan(datetime(2026, 12, 1, 22, tzinfo=UTC), MON_23 + timedelta(days=1), "quiet hours"),
    )
    assert blocked_spans(MON_23, TUE_07, UTC, None, None) == ()
    assert blocked_spans(TUE_07, MON_23, UTC, NIGHTS, None) == ()


def test_blocked_spans_follow_holidays() -> None:
    start, end = datetime(2026, 12, 6, 12, tzinfo=UTC), datetime(2026, 12, 7, 12, tzinfo=UTC)
    over = holiday(True).end  # Monday 00:00
    assert blocked_spans(start, end, UTC, NIGHTS, holiday(True)) == (
        BlockedSpan(over, over + timedelta(hours=7), "quiet hours"),  # quiet hours apply again after it
    )
    assert blocked_spans(start, end, UTC, NIGHTS, holiday(False)) == (
        BlockedSpan(start, over, "holiday mode"),
        BlockedSpan(over, over + timedelta(hours=7), "quiet hours"),
    )


@pytest.mark.parametrize("day", [date(2026, 3, 28), date(2026, 10, 24), date(2026, 11, 30)])
@pytest.mark.parametrize("away", [None, True, False])
def test_blocked_spans_agree_with_the_dispatcher(day: date, away: bool | None) -> None:
    """The plan and the guard rails must never disagree about a moment, also when the clocks change."""
    berlin = ZoneInfo("Europe/Berlin")
    start = datetime(day.year, day.month, day.day, 9, 7, tzinfo=UTC)
    h = None if away is None else holiday_from_dates(day, day + timedelta(days=1), away, berlin, start)
    spans = blocked_spans(start, start + timedelta(days=3), berlin, NIGHTS, h)
    for k in range(3 * 24 * 12):
        t = start + k * timedelta(minutes=5)
        planned = any(s.start <= t < s.end for s in spans)
        assert planned == (check_modes(t, berlin, NIGHTS, h).blocked is not None), t


# ------------------------------------------------------------------ guard rails


def test_guard_blocks_automatic_starts_and_wraps_up_automatic_runs_only() -> None:
    runs = [ActiveRun(1, "manual"), ActiveRun(2, "auto")]
    d = guard(IDLE, None, runs, 50.0, True, 2, modes_block="quiet hours until Tue 07:00: no automatic runs")
    assert [(s.run_id, s.reason) for s in d.stops] == [(2, ExitReason.PAUSED)]
    assert not d.auto_start and d.reason.startswith("quiet hours")
    assert not guard(IDLE, None, [], 50.0, True, 1, modes_block="holiday mode").auto_start
    assert guard(IDLE, None, [], 50.0, True, 1, modes_block=None).auto_start
    # Turned off, the reason says so, but automatic runs still wrap up in quiet hours.
    off = guard(IDLE, None, runs, 50.0, True, 2, auto_enabled=False, modes_block="quiet hours")
    assert "off" in off.reason and [s.run_id for s in off.stops] == [2]


# ------------------------------------------------------------------ store


def test_store_roundtrip(sm: sessionmaker[Session]) -> None:
    with sm.begin() as s:
        assert preferences.get_quiet_hours(s) is None
        preferences.set_quiet_hours(s, "mon-sun 22-24")
    with sm.begin() as s:
        q = preferences.get_quiet_hours(s)
        assert q is not None and q.spec == "mon-sun 22-24"
        with pytest.raises(ValueError, match="not a range"):
            preferences.set_quiet_hours(s, "nights")
    with sm.begin() as s:
        assert preferences.set_quiet_hours(s, None) is None
        assert preferences.get_quiet_hours(s) is None

    with sm.begin() as s:
        assert preferences.get_holiday(s, MON_12) is None
        preferences.set_holiday(s, holiday(True))
    with sm.begin() as s:
        assert preferences.get_holiday(s, MON_12) == holiday(True)
        assert preferences.get_holiday(s, datetime(2026, 12, 7, tzinfo=UTC)) is None  # over
        assert preferences.clear_holiday(s)
        assert not preferences.clear_holiday(s)


def test_a_broken_quiet_hours_value_is_quiet_all_week(sm: sessionmaker[Session]) -> None:
    from surplus.db.models import SettingRow

    with sm.begin() as s:
        s.add(SettingRow(key=preferences.QUIET_HOURS_KEY, value_json='"whenever"'))
    with sm.begin() as s:
        q = preferences.get_quiet_hours(s)
        assert q is not None and len(q.busy) == 7 * 96


# ------------------------------------------------------------------ dispatcher with a real run


async def test_quiet_hours_wrap_up_an_automatic_run(env: Env, paths: Paths) -> None:
    col = Collector(env.sm, paths, Settings(timezone="UTC"), env.clock, env.bus)
    d = Dispatcher(env.sm, env.clock, env.bus, col, env.svc, env.projects, 1)
    env.runtime.line_delay = 0.05
    env.runtime.agents.append(slow_agent)
    row = await env.svc.start("demo", "T-001", trigger="auto")
    await wait_running(env, row.id)
    await d.set_auto(True)
    assert (await d.tick()).stops == ()
    hour = env.clock.now().astimezone(UTC).hour
    await d.set_quiet_hours(f"mon-sun {hour:02d}:00-{hour + 1:02d}:00")
    assert d.status.modes is not None and d.status.modes.quiet_now
    assert d.status.decision is not None and d.status.decision.reason.startswith("quiet hours")
    await asyncio.wait_for(env.svc._tasks[row.id], 30)
    done = env.svc.get(row.id)
    assert done.exit_reason == "paused" and done.state == "awaiting_feedback"

    # A holiday that allows runs lifts the block; one that blocks them keeps it.
    today = env.clock.now().astimezone(UTC).date()
    await d.set_holiday(holiday_from_dates(today, today, True, UTC, env.clock.now()))
    assert d.status.modes is not None and d.status.modes.blocked is None
    await d.set_holiday(holiday_from_dates(today, today, False, UTC, env.clock.now()))
    assert d.status.modes is not None and (d.status.modes.blocked or "").startswith("holiday mode")
    await d.set_holiday(None)
    await d.set_quiet_hours(None)
    assert d.status.modes is not None and d.status.modes.blocked is None


# ------------------------------------------------------------------ API and CLI


def test_control_api(paths: Paths) -> None:
    clock = FakeClock(MON_23)
    app = create_app(paths, Settings(timezone="UTC"), clock, background=False)
    with TestClient(app, base_url="http://127.0.0.1:8765") as c:
        h = {"Authorization": f"Bearer {load_or_create_token(paths.api_token_file)}"}
        r = c.get("/api/control", headers=h).json()
        assert r["quiet_hours"] is None and not r["quiet_now"] and r["modes_block"] is None
        r = c.put("/api/control/quiet-hours", json={"spec": "mon-sun 22-24; mon-sun 0-7"}, headers=h)
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["quiet_now"] and body["quiet_until"].startswith("2026-12-01T07:00")
        assert body["modes_block"].startswith("quiet hours") and body["timezone"] == "UTC"
        assert c.put("/api/control/quiet-hours", json={"spec": "nights"}, headers=h).status_code == 422

        r = c.put(
            "/api/control/holiday",
            json={"first_day": "2026-11-30", "last_day": "2026-12-06", "allow_runs": True},
            headers=h,
        )
        body = r.json()
        assert r.status_code == 200 and body["holiday_now"] and body["holiday_allow_runs"]
        assert body["holiday_first_day"] == "2026-11-30" and body["holiday_last_day"] == "2026-12-06"
        assert body["modes_block"] is None  # the holiday lets runs through quiet hours
        bad = {"first_day": "2026-12-06", "last_day": "2026-11-30"}
        assert c.put("/api/control/holiday", json=bad, headers=h).status_code == 422
        body = c.delete("/api/control/holiday", headers=h).json()
        assert body["holiday_first_day"] is None and body["modes_block"] is not None
        assert c.put("/api/control/quiet-hours", json={"spec": None}, headers=h).json()["quiet_hours"] is None


def test_cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from surplus.cli import app

    for name, sub in (("DATA", "d"), ("CONFIG", "c"), ("CLAUDE", "cl"), ("PROJECTS_ROOT", "p")):
        monkeypatch.setenv(
            f"SURPLUS_{name}_DIR" if name != "PROJECTS_ROOT" else "SURPLUS_PROJECTS_ROOT", str(tmp_path / sub)
        )
    monkeypatch.setenv("SURPLUS_TZ", "UTC")
    run = CliRunner().invoke
    assert "No quiet hours" in run(app, ["quiet"]).output
    out = run(app, ["quiet", "mon-sun 22-24"])
    assert out.exit_code == 0 and "Quiet hours: mon-sun 22-24 (14 h a week)" in out.output, out.output
    assert run(app, ["quiet", "nights"]).exit_code != 0
    assert "removed" in run(app, ["quiet", "none"]).output

    assert "No holiday" in run(app, ["holiday"]).output
    first = (datetime.now(UTC) + timedelta(days=3)).date()
    last = first + timedelta(days=6)
    out = run(app, ["holiday", first.isoformat(), last.isoformat(), "--allow-runs"])
    assert out.exit_code == 0 and f"{first} to {last}: automatic runs at any hour" in out.output, out.output
    assert "no automatic runs" in run(app, ["holiday", first.isoformat()]).output
    assert run(app, ["holiday", "soon"]).exit_code != 0
    assert "ended" in run(app, ["holiday", "off"]).output
