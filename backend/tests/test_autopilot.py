# ruff: noqa: F811 - the run fixtures (`env`) are imported from test_runner_service
"""Automatic runs (ADR 0017): opt-in, guard rails, selection, budget and split mode, with real runs."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker
from test_guard_rails import manual_event
from test_runner_service import Env, env, git_identity, hello_agent, run_to_end  # noqa: F401 - fixtures
from typer.testing import CliRunner

from surplus import preferences
from surplus.clock import FakeClock
from surplus.collector.service import Collector
from surplus.config import Paths, Settings
from surplus.db.models import RunRow, SettingRow
from surplus.dispatcher import Dispatcher, DispatcherStatus, Waiting
from surplus.inbox import Inbox
from surplus.optimizer import control
from surplus.optimizer.budget import WeeklyBudget
from surplus.projects import backlog as bl
from surplus.projects import repo
from surplus.runner.service import PreflightError


@dataclass
class _Plan:
    allowed_now: float
    weekly: WeeklyBudget


@dataclass
class _Live:
    plan: _Plan | None


# The fixture's weekly reading is 5%: 95 free, 60 planned for agents, so a run may take the week to 65%.
WEEKLY = WeeklyBudget(free=95, manual_future=20, reserve=15, surplus=60, cap=90)


class FakePlanner:
    def __init__(self, allowed: float | None, weekly: WeeklyBudget = WEEKLY) -> None:
        self.allowed, self.weekly = allowed, weekly
        self.calls = 0
        self.agents_running = False  # what the last call asked for

    def current(self, agents_running: bool = False) -> _Live:
        self.calls += 1
        self.agents_running = agents_running
        return _Live(_Plan(self.allowed, self.weekly) if self.allowed is not None else None)


def make(e: Env, paths: Paths, allowed: float | None = 20.0) -> tuple[Dispatcher, FakePlanner]:
    planner = FakePlanner(allowed)
    col = Collector(e.sm, paths, Settings(), e.clock, e.bus)
    d = Dispatcher(e.sm, e.clock, e.bus, col, e.svc, e.projects, 1, planner)  # type: ignore[arg-type]
    return d, planner


def turn_on(e: Env) -> None:
    with e.sm.begin() as s:
        preferences.set_auto_runs(s, True)


async def settle(e: Env) -> None:
    for task in list(e.svc._tasks.values()):
        await asyncio.wait_for(task, 30)


async def test_off_by_default(env: Env, paths: Paths) -> None:
    d, planner = make(env, paths)
    decision = await d.loop_tick()
    assert not decision.auto_start and "off" in decision.reason
    assert planner.calls == 0 and env.svc.active_runs() == []
    assert d.status.auto_enabled is False


async def test_starts_the_selected_task_with_the_plan_budget(env: Env, paths: Paths) -> None:
    d, _ = make(env, paths, allowed=20.0)
    turn_on(env)
    env.runtime.agents.append(hello_agent())
    assert (await d.tick()).reason.startswith("20.0 pp")  # a page load decides, but never starts
    assert env.svc.active_runs() == []
    decision = await d.loop_tick()
    assert "started r1 on demo/T-001" in decision.reason
    row = env.svc.get(1)
    assert row.trigger == "auto" and row.mode == "work"
    assert row.cap_five_hour_pct == pytest.approx(10 + 20)  # used now + allowed_now, under the 85 hard stop
    assert row.budget_pct == pytest.approx(20)
    assert row.cap_weekly_pct == pytest.approx(65)  # weekly used + the plan's weekly surplus (ADR 0021)
    await settle(env)
    assert env.svc.get(1).state == "awaiting_feedback"
    # Reopened while its run still waits for review: it is not started a second time.
    _, h = repo.ProjectFiles(env.folder).read(repo.DocName.BACKLOG)
    env.projects.update_task("demo", "T-001", h, done=False)
    decision = await d.loop_tick()
    assert "nothing to run" in decision.reason and "waits for your review" in decision.reason


@pytest.mark.parametrize("blocker", ["paused", "active", "small"])
async def test_no_start_when_the_guard_rails_say_no(env: Env, paths: Paths, blocker: str) -> None:
    d, planner = make(env, paths, allowed=3.0 if blocker == "small" else 20.0)
    turn_on(env)
    if blocker == "paused":
        with env.sm.begin() as s:
            control.set_pause(s, env.clock.now(), None)
    if blocker == "active":
        manual_event(env)
    decision = await d.loop_tick()
    assert not decision.auto_start and env.svc.active_runs() == []
    assert planner.calls == (1 if blocker == "small" else 0)  # no planning when a start is impossible


async def test_large_task_in_a_small_slot_is_split(env: Env, paths: Paths) -> None:
    _, h = repo.ProjectFiles(env.folder).read(repo.DocName.BACKLOG)
    env.projects.update_task("demo", "T-001", h, done=True)
    _, h = repo.ProjectFiles(env.folder).read(repo.DocName.BACKLOG)
    env.projects.add_task("demo", h, "Big rewrite", priority=1, size=bl.Size.L, acceptance="all of it")
    d, _ = make(env, paths, allowed=10.0)
    turn_on(env)
    env.runtime.agents.append(hello_agent())
    decision = await d.loop_tick()
    assert "smaller tasks" in decision.reason
    row = env.svc.active_runs()[0]
    assert row.mode == "split"
    await settle(env)
    prompt = (env.svc.run_dir(row.id) / "prompt.md").read_text()
    assert "split the task, do not implement it" in prompt


async def test_refused_start_backs_off(env: Env, paths: Paths) -> None:
    d, _ = make(env, paths, allowed=20.0)
    turn_on(env)
    env.runtime.image = False
    first = await d.loop_tick()
    assert "could not start" in first.reason and "runner image" in first.reason
    second = await d.loop_tick()
    assert "nothing to run" in second.reason  # T-001 is in its 30-minute back-off


def test_cli_auto(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from surplus.cli import app

    for name in ("DATA", "CONFIG", "CLAUDE"):
        monkeypatch.setenv(f"SURPLUS_{name}_DIR", str(tmp_path / name))
    run = CliRunner()
    assert "off" in run.invoke(app, ["auto"]).output
    assert "ON" in run.invoke(app, ["auto", "on"]).output
    assert "ON" in run.invoke(app, ["auto"]).output
    assert "off" in run.invoke(app, ["auto", "off"]).output
    assert run.invoke(app, ["auto", "maybe"]).exit_code != 0


async def test_a_simulated_stretch_of_the_day(env: Env, paths: Paths) -> None:
    """Minute ticks with a fake clock: start, the user arrives (kill switch): the running agent goes on
    (ADR 0038) but nothing new starts while they work; a new start once they have been idle for 10 minutes."""
    from datetime import timedelta

    from test_guard_rails import slow_agent

    _, h = repo.ProjectFiles(env.folder).read(repo.DocName.BACKLOG)
    env.projects.add_task("demo", h, "Second", priority=1, size=bl.Size.S, acceptance="done")
    d, _ = make(env, paths, allowed=20.0)
    turn_on(env)
    env.runtime.line_delay = 0.05
    env.runtime.agents.extend([slow_agent, hello_agent()])

    first = await d.loop_tick()
    assert "started r1" in first.reason
    for _ in range(100):
        if env.svc.get(1).state == "running":
            break
        await asyncio.sleep(0.02)
    env.clock.advance(timedelta(minutes=1))
    manual_event(env)  # the user starts working
    env.clock.advance(timedelta(minutes=1))
    held = await d.loop_tick()
    assert held.stops == () and not held.auto_start
    await settle(env)
    assert env.svc.get(1).exit_reason == "completed"

    for minute in range(9):  # still active: activity counts for 10 minutes
        env.clock.advance(timedelta(minutes=1))
        assert not (await d.loop_tick()).auto_start, minute
    with env.sm() as session:
        assert session.scalar(select(func.count()).select_from(RunRow)) == 1  # no start while active

    env.clock.advance(timedelta(minutes=2))
    resumed = await d.loop_tick()
    assert "started r2" in resumed.reason
    await settle(env)
    assert env.svc.get(2).trigger == "auto"


async def test_weekly_target_lets_an_auto_run_past_90_but_never_past_the_cap(env: Env, paths: Paths) -> None:
    """In the end-of-week sweep with target 100 the plan's weekly cap is 100; the run's weekly stop follows
    it (minus nothing: the plan has 9 pp of room above 90)."""
    late = WeeklyBudget(free=95, manual_future=1, reserve=1.5, surplus=99, cap=100)
    planner = FakePlanner(20.0, late)
    col = Collector(env.sm, paths, Settings(), env.clock, env.bus)
    d = Dispatcher(env.sm, env.clock, env.bus, col, env.svc, env.projects, 1, planner)  # type: ignore[arg-type]
    turn_on(env)
    env.runtime.agents.append(hello_agent())
    decision = await d.loop_tick()
    assert "started r1" in decision.reason
    assert env.svc.get(1).cap_weekly_pct == pytest.approx(100)  # min(cap 100, 5 + 99)
    await settle(env)


def test_project_md_weekly_cap_still_wins(env: Env) -> None:
    meta = env.projects.snapshot("demo").meta
    assert meta is not None
    assert env.svc.project_limits(meta, 100).max_weekly_pct == 100
    stricter = meta.model_copy(update={"max_weekly_pct": 80.0})
    assert env.svc.project_limits(stricter, 100).max_weekly_pct == 80
    assert env.svc.project_limits(stricter).max_weekly_pct == 80
    assert env.svc.project_limits(meta).max_weekly_pct == 90  # manual runs keep the global default


def test_cli_target(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from surplus.cli import app

    for name in ("DATA", "CONFIG", "CLAUDE"):
        monkeypatch.setenv(f"SURPLUS_{name}_DIR", str(tmp_path / name))
    run = CliRunner()
    assert "Weekly target: 90%" in run.invoke(app, ["target"]).output
    out = run.invoke(app, ["target", "100"])
    assert out.exit_code == 0 and "Weekly target: 100%" in out.output and "48 h" in out.output
    assert "Weekly target: 100%" in run.invoke(app, ["target"]).output
    assert run.invoke(app, ["target", "101"]).exit_code != 0


# ------------------------------------------------------------------ ADR 0024: while active, parallel runs


def set_prefs(e: Env, while_active: bool | None = None, parallel: int | None = None) -> None:
    with e.sm.begin() as s:
        if while_active is not None:
            preferences.set_run_while_active(s, while_active)
        if parallel is not None:
            preferences.set_parallel_runs(s, parallel)


async def wait_running(e: Env, run_id: int) -> None:
    for _ in range(200):
        if e.svc.get(run_id).state == "running":
            return
        await asyncio.sleep(0.02)
    raise AssertionError("run did not start")


async def test_while_active_an_automatic_run_starts_and_keeps_going(env: Env, paths: Paths) -> None:
    from test_guard_rails import slow_agent

    d, planner = make(env, paths, allowed=20.0)
    turn_on(env)
    set_prefs(env, while_active=True)
    env.runtime.line_delay = 0.02
    env.runtime.agents.append(slow_agent)
    manual_event(env)  # the user is working
    started = await d.loop_tick()
    assert "started r1" in started.reason and started.reason.startswith("you are active")
    await wait_running(env, 1)
    again = await d.loop_tick()
    assert again.stops == () and planner.calls == 2  # re-planned while the automatic run works
    await settle(env)
    assert env.svc.get(1).exit_reason == "completed"
    assert d.status.run_while_active is True


async def test_a_run_next_to_an_active_user_still_follows_the_plan(env: Env, paths: Paths) -> None:
    """ADR 0038 with ADR 0024: without while-active a running agent goes on when the user comes back, but it is
    re-planned every tick (with the normal reserve) and stops when the plan has no room left."""
    from test_guard_rails import slow_agent

    d, planner = make(env, paths, allowed=20.0)
    turn_on(env)
    set_prefs(env, parallel=2)
    env.runtime.line_delay = 0.05
    env.runtime.agents.append(slow_agent)
    assert "started r1" in (await d.loop_tick()).reason
    assert planner.agents_running is False
    await wait_running(env, 1)
    manual_event(env)
    held = await d.loop_tick()
    assert held.stops == () and not held.auto_start  # a free slot and room, but no new run
    assert planner.calls == 2 and planner.agents_running is True
    planner.allowed = 0.0
    out = await d.loop_tick()
    assert [s.run_id for s in out.stops] == [1]
    await settle(env)
    assert env.svc.get(1).exit_reason == "budget_exhausted"


async def test_parallel_runs_start_side_by_side_on_different_tasks(env: Env, paths: Paths) -> None:
    from test_guard_rails import slow_agent

    _, h = repo.ProjectFiles(env.folder).read(repo.DocName.BACKLOG)
    env.projects.add_task("demo", h, "Second", priority=1, size=bl.Size.S, acceptance="done")
    _, h = repo.ProjectFiles(env.folder).read(repo.DocName.BACKLOG)
    env.projects.add_task("demo", h, "Third", priority=1, size=bl.Size.S, acceptance="done")
    d, planner = make(env, paths, allowed=30.0)
    turn_on(env)
    set_prefs(env, parallel=2)
    env.runtime.line_delay = 0.05
    env.runtime.agents.extend([slow_agent, slow_agent])
    assert "started r1" in (await d.loop_tick()).reason
    await wait_running(env, 1)
    second = await d.loop_tick()
    assert "started r2" in second.reason and "15.0 for a run next to 1 running" in second.reason
    r1, r2 = env.svc.get(1), env.svc.get(2)
    assert {r1.task_id, r2.task_id} == {"T-001", "T-002"}  # never the same task twice
    # Both share one budget: the same absolute hard stop, used now + allowed_now.
    assert r1.cap_five_hour_pct == pytest.approx(r2.cap_five_hour_pct)
    full = await d.loop_tick()
    assert not full.auto_start and "2 runs are in progress (at most 2 at once)" in full.reason
    # The plan runs out: both automatic runs wrap up.
    await wait_running(env, 2)
    planner.allowed = 0.0
    out = await d.loop_tick()
    assert sorted(s.run_id for s in out.stops) == [1, 2]
    await settle(env)
    assert {env.svc.get(i).exit_reason for i in (1, 2)} == {"budget_exhausted"}


async def test_the_runner_refuses_more_runs_than_the_setting_and_the_same_task_twice(env: Env) -> None:
    from test_guard_rails import slow_agent

    from surplus.runner.service import PreflightError

    env.runtime.line_delay = 0.05
    env.runtime.agents.extend([slow_agent, slow_agent])
    _, h = repo.ProjectFiles(env.folder).read(repo.DocName.BACKLOG)
    env.projects.add_task("demo", h, "Second", priority=1, size=bl.Size.S, acceptance="done")
    first = await env.svc.start("demo", "T-001")
    with pytest.raises(PreflightError, match="another run is in progress"):
        await env.svc.start("demo", "T-002")
    set_prefs(env, parallel=2)
    with pytest.raises(PreflightError, match="a run of T-001 is already in progress"):
        await env.svc.start("demo", "T-001")
    second = await env.svc.start("demo", "T-002")
    assert any("2 runs are in progress (at most 2" in p for p in env.svc.preflight("demo", "T-002").problems)
    for rid in (first.id, second.id):
        await asyncio.wait_for(env.svc._tasks[rid], 30)


def test_cli_while_active_and_parallel(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from surplus.cli import app

    for name in ("DATA", "CONFIG", "CLAUDE"):
        monkeypatch.setenv(f"SURPLUS_{name}_DIR", str(tmp_path / name))
    run = CliRunner()
    assert "hold back while you work" in run.invoke(app, ["while-active"]).output
    assert "keep running while you work" in run.invoke(app, ["while-active", "on"]).output
    assert "keep running" in run.invoke(app, ["while-active"]).output
    assert run.invoke(app, ["while-active", "maybe"]).exit_code != 0
    assert "One run at a time" in run.invoke(app, ["parallel"]).output
    assert "Up to 3 runs at once" in run.invoke(app, ["parallel", "3"]).output
    assert "Up to 3 runs" in run.invoke(app, ["parallel"]).output
    assert run.invoke(app, ["parallel", "5"]).exit_code != 0


def test_forecast_risk_preference_roundtrip(env: Env) -> None:
    with env.sm.begin() as s:
        assert preferences.forecast_risk(s) == "cautious"
        assert preferences.set_forecast_risk(s, "balanced") == "balanced"
    with env.sm.begin() as s:
        assert preferences.forecast_risk(s) == "balanced"
        with pytest.raises(ValueError, match="one of"):
            preferences.set_forecast_risk(s, "wild")
        row = s.get(SettingRow, preferences.FORECAST_RISK_KEY)
        assert row is not None
        row.value_json = '"reckless"'  # a hand-edited value falls back to the safe default
    with env.sm() as s:
        assert preferences.forecast_risk(s) == "cautious"


def test_cli_forecast(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from surplus.cli import app

    for name in ("DATA", "CONFIG", "CLAUDE"):
        monkeypatch.setenv(f"SURPLUS_{name}_DIR", str(tmp_path / name))
    run = CliRunner()
    assert "Forecast: cautious" in run.invoke(app, ["forecast"]).output
    out = run.invoke(app, ["forecast", "balanced"])
    assert out.exit_code == 0 and "75th-percentile" in out.output
    assert "Forecast: balanced" in run.invoke(app, ["forecast"]).output
    assert run.invoke(app, ["forecast", "wild"]).exit_code != 0


async def test_a_plan_stop_before_the_container_starts_is_not_a_failure(env: Env) -> None:
    """Review of ADR 0024: such stops must never count toward the 3-failures circuit breaker."""
    from surplus.runner.state import ExitReason

    env.runtime.agents.append(hello_agent())
    row = await env.svc.start("demo", "T-001", trigger="auto")
    await env.svc.stop(
        row.id, ExitReason.BUDGET, "the plan has no room left for agents in this 5-hour window"
    )
    await asyncio.wait_for(env.svc._tasks[row.id], 30)
    done = env.svc.get(row.id)
    assert done.state != "failed", (done.state, done.exit_reason, done.error)


# ------------------------------------------------------------------ idle because of the user (T-043)


async def reopened_after_a_run(e: Env) -> None:
    """r1 on T-001 waits for review, asked Q1 and proposed T-002; the user opened T-001 again."""
    e.runtime.agents.append(hello_agent())
    await run_to_end(e)
    _, h = repo.ProjectFiles(e.folder).read(repo.DocName.BACKLOG)
    e.projects.update_task("demo", "T-001", h, done=False)


async def test_waiting_counts_what_the_user_can_unblock_and_follows_their_actions(
    env: Env, paths: Paths
) -> None:
    d, _ = make(env, paths)
    d.inbox = Inbox(env.sm, env.clock, env.bus, env.projects)
    turn_on(env)
    await reopened_after_a_run(env)
    await d.tick()
    assert d.status.waiting is None  # a page load does not look for work by itself
    await d.loop_tick()
    assert d.status.waiting == Waiting(0, 1, 1, (), ("demo",))  # the question comes before the review
    d.inbox.answer("demo", 1, "Q1", "B")
    await d.tick()  # the next page load already knows about the answer
    assert d.status.waiting == Waiting(1, 0, 1, (1,), ("demo",))
    _, h = repo.ProjectFiles(env.folder).read(repo.DocName.BACKLOG)
    env.projects.decide_proposals("demo", ["T-002"], "accept", h)
    await d.tick()
    assert d.status.waiting is None  # there is work again; only the loop starts it
    assert env.svc.active_runs() == []


async def test_a_task_starts_only_after_the_work_it_depends_on_is_merged(env: Env, paths: Paths) -> None:
    """Surplus ticks a task off when its tests pass: before the merge, its work is not in the project yet."""
    d, _ = make(env, paths)
    turn_on(env)
    env.runtime.agents.append(hello_agent())
    _, h = repo.ProjectFiles(env.folder).read(repo.DocName.BACKLOG)
    env.projects.add_task("demo", h, "Say more", 0, bl.Size.S, None, after=("T-001",))
    pf = env.svc.preflight("demo", "T-002")
    assert pf.ok and "T-002 waits for T-001 to be done" in pf.warnings  # the user may still start it
    with pytest.raises(PreflightError, match="T-002 waits for T-001"):
        await env.svc.start("demo", "T-002", trigger="auto")

    await d.loop_tick()
    assert [r.task_id for r in env.svc.active_runs()] == ["T-001"]  # P0, but it has to wait
    await settle(env)
    backlog = env.projects.snapshot("demo").backlog
    assert backlog is not None and backlog.get("T-001").done
    assert env.svc.get(1).state == "awaiting_feedback"
    await d.loop_tick()
    assert env.svc.active_runs() == []
    assert d.status.waiting is not None
    assert (d.status.waiting.review, d.status.waiting.review_runs) == (1, (1,))
    assert "T-002 waits for your review of the work on T-001" in env.svc.preflight("demo", "T-002").warnings

    await env.svc.merge(1)
    env.runtime.agents.append(hello_agent())
    await d.loop_tick()
    assert [r.task_id for r in env.svc.active_runs()] == ["T-002"]
    await settle(env)


async def test_a_project_with_three_unmerged_runs_waits_for_the_user(env: Env, paths: Paths) -> None:
    d, _ = make(env, paths)
    turn_on(env)
    _, h = repo.ProjectFiles(env.folder).read(repo.DocName.BACKLOG)
    for n in range(2, 6):
        h = env.projects.add_task("demo", h, f"Task {n}", 1, bl.Size.S, None)
    env.runtime.agents += [hello_agent() for _ in range(3)]
    for _ in range(3):
        await d.loop_tick()
        await settle(env)
    waiting = env.svc.unmerged().to_merge("demo")
    assert waiting == {"T-001", "T-002", "T-003"}
    await d.loop_tick()
    assert env.svc.active_runs() == []
    assert d.status.waiting is not None and d.status.waiting.review_runs == (1, 2, 3)
    assert env.svc.preflight("demo", "T-004").ok  # the user may still start one

    await env.svc.discard(1)
    env.runtime.agents.append(hello_agent())
    await d.loop_tick()
    assert len(env.svc.active_runs()) == 1
    await settle(env)


async def test_a_run_replaced_by_its_combined_run_is_not_counted(
    env: Env, paths: Paths, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The Review page lists the combined run instead, so the banner must not count both (ADR 0037)."""
    d, _ = make(env, paths)
    turn_on(env)
    await reopened_after_a_run(env)
    await d.loop_tick()
    assert d.status.waiting is not None and d.status.waiting.review_runs == (1,)
    monkeypatch.setattr(env.svc, "fix_of", lambda run_id: env.svc.get(run_id))  # state: awaiting_feedback
    await d.loop_tick()
    assert d.status.waiting is not None and d.status.waiting.review_runs == ()


@pytest.mark.parametrize("blocker", ["off", "paused", "active", "no room"])
async def test_not_waiting_on_the_user_when_something_else_holds_runs_back(
    env: Env, paths: Paths, blocker: str
) -> None:
    d, planner = make(env, paths)
    turn_on(env)
    await reopened_after_a_run(env)
    await d.loop_tick()
    assert d.status.waiting is not None
    if blocker == "off":
        await d.set_auto(False)
    elif blocker == "paused":
        await d.pause(None)
    elif blocker == "active":
        manual_event(env)
    else:
        planner.allowed = 3.0
    await d.tick()
    assert d.status.waiting is None
    await d.loop_tick()
    assert d.status.waiting is None


async def test_not_waiting_while_an_automatic_run_works_next_to_a_free_slot(env: Env, paths: Paths) -> None:
    from test_guard_rails import slow_agent

    d, _ = make(env, paths, allowed=60.0)
    turn_on(env)
    set_prefs(env, parallel=2)
    _, h = repo.ProjectFiles(env.folder).read(repo.DocName.BACKLOG)
    env.projects.add_task("demo", h, "An idea", priority=2, size=None, acceptance=None, proposed=True)
    env.runtime.line_delay = 0.05
    env.runtime.agents.append(slow_agent)
    assert "started r1" in (await d.loop_tick()).reason
    decision = await d.loop_tick()
    assert decision.auto_start and "nothing to run" in decision.reason  # the second slot is free
    assert d.status.waiting is None
    await settle(env)


async def test_control_api_carries_the_waiting_counts(sm: sessionmaker[Session]) -> None:
    from surplus.api.control import _out

    d = SimpleNamespace(
        sm=sm,
        status=DispatcherStatus(waiting=Waiting(1, 2, 3, (7,), ("demo",))),
        collector=SimpleNamespace(settings=Settings()),
        clock=FakeClock(datetime(2026, 11, 25, 12, tzinfo=UTC)),
        runs=SimpleNamespace(kept_going=lambda since: []),
    )
    out = _out(d).model_dump()  # type: ignore[arg-type]
    assert out["waiting"] == {
        "review": 1,
        "answer": 2,
        "proposed": 3,
        "review_runs": [7],
        "proposed_projects": ["demo"],
    }
    d.status.waiting = None
    assert _out(d).waiting is None  # type: ignore[arg-type]
