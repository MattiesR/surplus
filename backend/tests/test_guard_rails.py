# ruff: noqa: F811 - the run fixtures (`env`) are imported from test_runner_service
"""Guard rails (plan §7.3): pure decisions, the pause store, and the dispatcher shell with real runs."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from pathlib import Path

import pytest
from fixtures.fake_runtime import init, limits, report_block, result, text
from sqlalchemy import delete
from sqlalchemy.orm import Session, sessionmaker
from test_runner_service import Env, commit_hello, env, git_identity  # noqa: F401 - fixtures
from typer.testing import CliRunner

from surplus.collector.service import Collector
from surplus.collector.store import insert_events
from surplus.config import Paths, Settings
from surplus.db.models import LimitReadingRow, RunRow
from surplus.dispatcher import Dispatcher
from surplus.domain.models import TokenCounts, UsageEvent, UsageSourceKind
from surplus.optimizer import control
from surplus.optimizer.guard_rails import ActiveRun, FinishedRun, Stop, breaker_trips, guard, kept_going
from surplus.predictor.activity import Activity
from surplus.projects import repo
from surplus.runner.service import PreflightError
from surplus.runner.state import ExitReason

from conftest import T0

IDLE = Activity(False, None, None)
BUSY = Activity(True, "a manual Claude Code session 2 min ago", T0)
RUNS = [ActiveRun(1, "manual"), ActiveRun(2, "auto")]


# ------------------------------------------------------------------ pure decisions


def test_pause_stops_every_run_and_blocks_starts() -> None:
    d = guard(IDLE, "paused until you resume", RUNS, 50.0, True, 1)
    assert [(s.run_id, s.reason) for s in d.stops] == [(1, ExitReason.PAUSED), (2, ExitReason.PAUSED)]
    assert not d.auto_start


def test_kill_switch_blocks_starts_but_running_agents_keep_going() -> None:
    """ADR 0038: a question in a chat is paid from the user's own room; running agents keep to their hard
    stops instead of losing their work."""
    d = guard(BUSY, None, RUNS, 50.0, True, 1)
    assert d.stops == ()
    assert not d.auto_start and d.reason.startswith("kill switch")
    assert "no new automatic runs" in d.reason and "keep to their hard stops" in d.reason
    idle = guard(BUSY, None, [], 50.0, True, 1)
    assert not idle.auto_start and "keep to their" not in idle.reason


def test_kill_switch_stops_automatic_runs_without_fresh_readings() -> None:
    """Stale readings: the hard stops cannot see the user's spend, so Surplus's own runs wrap up."""
    d = guard(BUSY, None, RUNS, 50.0, False, 1)
    assert [(s.run_id, s.reason) for s in d.stops] == [(2, ExitReason.USER_ACTIVE)]
    assert not d.auto_start and "no fresh readings" in d.stops[0].detail


@pytest.mark.parametrize(
    ("allowed", "fresh", "active", "why"),
    [
        (None, True, [], "no plan yet"),
        (50.0, False, [], "no fresh reset"),
        (50.0, True, [ActiveRun(1, "manual")], "in progress"),
        (2.0, True, [], "needs 5"),
    ],
)
def test_auto_start_needs_room_fresh_resets_and_a_free_slot(
    allowed: float | None, fresh: bool, active: list[ActiveRun], why: str
) -> None:
    d = guard(IDLE, None, active, allowed, fresh, 1)
    assert not d.auto_start and why in d.reason and d.stops == ()
    assert guard(IDLE, None, [], 6.0, True, 1).auto_start
    off = guard(IDLE, None, [], 60.0, True, 1, auto_enabled=False)
    assert not off.auto_start and "off" in off.reason


def test_new_code_of_surplus_itself_holds_back_starts_but_stops_nothing() -> None:
    d = guard(IDLE, None, [ActiveRun(1, "auto")], 60.0, True, 2, new_code="new code")
    assert not d.auto_start and d.stops == () and d.reason == "new code"
    quiet = guard(IDLE, None, [ActiveRun(1, "auto")], 60.0, True, 2, modes_block="quiet", new_code="new code")
    assert len(quiet.stops) == 1  # the other rules still hold


def test_while_active_keeps_automatic_runs_going_and_may_start() -> None:
    """ADR 0024: the user lets agents run while they work. Nothing stops, starts are allowed, and the reason
    says so."""
    d = guard(BUSY, None, [ActiveRun(2, "auto")], 20.0, True, 2, while_active=True)
    assert d.stops == () and d.auto_start
    assert d.reason.startswith("you are active, and agents may run while you work")
    assert d.room == pytest.approx(10.0)  # shared with the run that is already working
    assert guard(BUSY, None, RUNS, 50.0, True, 1, while_active=True).stops == ()
    # The pause still beats everything.
    paused = guard(BUSY, "paused until you resume", RUNS, 50.0, True, 2, while_active=True)
    assert len(paused.stops) == 2 and not paused.auto_start


def test_running_agents_next_to_an_active_user_obey_the_plan_and_quiet_hours() -> None:
    """ADR 0038 with ADR 0024 and 0030: the user's activity does not stop runs, an empty plan and quiet hours do."""
    empty = guard(BUSY, None, RUNS, 0.0, True, 2)
    assert [(s.run_id, s.reason) for s in empty.stops] == [(2, ExitReason.BUDGET)]
    assert empty.reason.startswith("kill switch") and "no room left" in empty.reason
    quiet = guard(BUSY, None, RUNS, 50.0, True, 2, modes_block="quiet hours until Tue 07:00")
    assert [(s.run_id, s.reason) for s in quiet.stops] == [(2, ExitReason.PAUSED)]
    assert quiet.reason.startswith("kill switch") and "quiet hours" in quiet.reason
    several = [ActiveRun(2, "auto"), ActiveRun(3, "auto")]
    assert guard(BUSY, None, several, 20.0, True, 4).stops == ()
    assert not empty.auto_start and not quiet.auto_start


def test_kept_going_marks_working_runs_next_to_an_active_user() -> None:
    before, after = T0 - timedelta(minutes=5), T0 + timedelta(minutes=1)
    runs = [
        ActiveRun(1, "manual", before),
        ActiveRun(2, "auto", before),
        ActiveRun(3, "auto", after),  # started after the user's last sign of activity
        ActiveRun(4, "auto"),  # its agent does not work (yet, or any more)
    ]
    assert kept_going(BUSY, runs, ()) == (1, 2)
    assert kept_going(BUSY, runs, [Stop(2, ExitReason.USER_ACTIVE, "")]) == (1,)
    assert kept_going(IDLE, runs, ()) == ()


def test_automatic_runs_stop_when_the_plan_has_no_room_left() -> None:
    d = guard(IDLE, None, RUNS, 0.0, True, 2)
    assert [(s.run_id, s.reason) for s in d.stops] == [(2, ExitReason.BUDGET)]  # manual runs keep going
    assert not d.auto_start and "no room left" in d.reason
    assert guard(IDLE, None, RUNS, None, True, 2).stops == ()  # no plan: the runner's hard stops still hold
    assert guard(IDLE, None, [ActiveRun(1, "manual")], 0.0, True, 2).stops == ()


@pytest.mark.parametrize(
    ("allowed", "active", "limit", "start", "room", "why"),
    [
        (12.0, [ActiveRun(1, "auto")], 2, True, 6.0, "6.0 for a run next to 1 running"),
        (8.0, [ActiveRun(1, "auto")], 2, False, None, "shared by 2 runs; a run needs 5"),
        (50.0, [ActiveRun(1, "auto"), ActiveRun(2, "manual")], 2, False, None, "2 runs are in progress"),
        (50.0, [ActiveRun(1, "manual")], 1, False, None, "a run is in progress"),
        (50.0, [], 3, True, 50.0, "50.0 pp of the 5-hour window allowed now"),
    ],
)
def test_parallel_runs_share_the_plan(
    allowed: float, active: list[ActiveRun], limit: int, start: bool, room: float | None, why: str
) -> None:
    d = guard(IDLE, None, active, allowed, True, limit)
    assert d.auto_start is start and d.room == room and why in d.reason, d.reason


def test_breaker() -> None:
    fails = [FinishedRun(i, True) for i in (3, 4, 5)]
    assert breaker_trips(fails, None)
    assert not breaker_trips(fails, 5)  # resumed after this trip: not again until a new failure
    assert breaker_trips([*fails, FinishedRun(6, True)], 5)
    assert not breaker_trips([*fails, FinishedRun(6, False)], None)  # a success resets the count
    assert not breaker_trips(fails[:2], None)


# ------------------------------------------------------------------ pause store and CLI


def test_pause_roundtrip(sm: sessionmaker[Session]) -> None:
    with sm.begin() as s:
        state = control.set_pause(s, T0, timedelta(hours=4), "  demo day  ")
    assert state.reason == "demo day" and "until" in state.describe()
    with sm() as s:
        assert control.get_pause(s, T0 + timedelta(hours=3, minutes=59)) is not None
        assert control.get_pause(s, T0 + timedelta(hours=4)) is None  # expired = not paused
    with sm.begin() as s:
        control.set_pause(s, T0, None)
    with sm() as s:
        p = control.get_pause(s, T0 + timedelta(days=400))
        assert p is not None and p.indefinite
    with sm.begin() as s:
        assert control.clear_pause(s)
        assert not control.clear_pause(s)


@pytest.mark.parametrize("bad", ["", "4", "4x", "-1h", "0m", "31d", "4 hours"])
def test_parse_duration_rejects(bad: str) -> None:
    with pytest.raises(ValueError, match=r"duration|between"):
        control.parse_duration(bad)


def test_parse_duration() -> None:
    assert control.parse_duration("90m") == timedelta(minutes=90)
    assert control.parse_duration("1.5h") == timedelta(hours=1, minutes=30)
    assert control.parse_duration("2d") == timedelta(days=2)


def test_cli_pause_and_resume(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from surplus.cli import app

    for name, sub in (("DATA", "d"), ("CONFIG", "c"), ("CLAUDE", "cl"), ("PROJECTS_ROOT", "p")):
        monkeypatch.setenv(
            f"SURPLUS_{name}_DIR" if name != "PROJECTS_ROOT" else "SURPLUS_PROJECTS_ROOT", str(tmp_path / sub)
        )

    out = CliRunner().invoke(app, ["pause", "4h", "--reason", "deadline"])
    assert out.exit_code == 0 and "paused until" in out.output and "deadline" in out.output, out.output
    assert CliRunner().invoke(app, ["pause", "soon"]).exit_code != 0
    assert "Resumed" in CliRunner().invoke(app, ["resume"]).output
    assert "not paused" in CliRunner().invoke(app, ["resume"]).output


# ------------------------------------------------------------------ the dispatcher with real runs


def slow_agent(ws: Path, argv: list[str], prompt: str, secrets: dict[str, str]) -> list[str]:
    commit_hello(ws)
    return [init(), *[text(f"step {i}") for i in range(40)], limits(12, 6), result(report_block())]


def dispatcher(e: Env, paths: Paths) -> Dispatcher:
    col = Collector(e.sm, paths, Settings(), e.clock, e.bus)
    return Dispatcher(e.sm, e.clock, e.bus, col, e.svc, e.projects, 1)


async def wait_running(e: Env, run_id: int) -> None:
    for _ in range(200):
        if e.svc.get(run_id).state == "running":
            return
        await asyncio.sleep(0.02)
    raise AssertionError("run did not start")


def manual_event(e: Env, at_offset: timedelta = timedelta(0), message_id: str = "manual-1") -> None:
    with e.sm.begin() as s:
        insert_events(
            s,
            [
                UsageEvent(
                    message_id=message_id,
                    ts=e.clock.now() + at_offset,
                    source=UsageSourceKind.CC_LOG,
                    session_id="mine",
                    model="claude-sonnet-5-5",
                    tokens=TokenCounts(input=10, output=10),
                )
            ],
        )


async def test_a_question_in_a_chat_does_not_stop_an_automatic_run(env: Env, paths: Paths) -> None:
    """T-022 / ADR 0038: the user asks Claude something while an agent works. The kill switch holds back
    new runs within one tick (60 s), but the running agent finishes its work within its hard stops."""
    assert Settings().tick_seconds <= 60
    d = dispatcher(env, paths)
    env.runtime.line_delay = 0.02
    env.runtime.agents.append(slow_agent)
    row = await env.svc.start("demo", "T-001", trigger="auto")
    await wait_running(env, row.id)
    manual_event(env)
    env.clock.advance(timedelta(seconds=59))  # the next tick, at most a minute after the activity
    decision = await d.tick()
    assert decision.stops == () and not decision.auto_start
    assert "no new automatic runs" in decision.reason and "keep to their hard stops" in decision.reason
    assert d.status.activity is not None and d.status.activity.active
    seen = d.status.activity.last_seen
    assert env.svc.get(row.id).kept_going_at == seen
    env.clock.advance(timedelta(seconds=30))
    manual_event(env, message_id="manual-2")
    await d.tick()
    assert d.status.activity.last_seen != seen
    assert env.svc.get(row.id).kept_going_at == seen  # the first time stays
    await asyncio.wait_for(env.svc._tasks[row.id], 30)
    done = env.svc.get(row.id)
    assert done.exit_reason == "completed" and done.kept_going_at == seen and done.ended_at is not None
    assert [r.id for r in env.svc.kept_going(done.ended_at)] == [row.id]
    assert env.svc.kept_going(done.ended_at + timedelta(seconds=1)) == []  # ended too long ago


async def test_kill_switch_wraps_up_an_automatic_run_when_readings_are_stale(env: Env, paths: Paths) -> None:
    """Without fresh readings the hard stops cannot protect the user's room: the kill switch wraps the
    automatic run up on the next tick (within 60 s of the activity)."""
    d = dispatcher(env, paths)
    env.runtime.line_delay = 0.05
    env.runtime.agents.append(slow_agent)
    row = await env.svc.start("demo", "T-001", trigger="auto")
    await wait_running(env, row.id)
    assert (await d.tick()).stops == ()  # idle user: nothing happens
    with env.sm.begin() as s:
        s.execute(delete(LimitReadingRow))  # no reading with reset times any more
    manual_event(env)
    env.clock.advance(timedelta(seconds=59))
    decision = await d.tick()
    assert [s.run_id for s in decision.stops] == [row.id]
    await asyncio.wait_for(env.svc._tasks[row.id], 30)
    done = env.svc.get(row.id)
    assert done.exit_reason == "user_active" and done.state == "awaiting_feedback"  # work kept, reported
    assert done.kept_going_at is None  # it was stopped, so it did not keep going
    assert env.svc.get(row.id).trigger == "auto"
    assert d.status.activity is not None and d.status.activity.active


async def test_manual_runs_keep_going_while_the_user_is_active(env: Env, paths: Paths) -> None:
    d = dispatcher(env, paths)
    env.runtime.line_delay = 0.02
    env.runtime.agents.append(slow_agent)
    row = await env.svc.start("demo", "T-001")
    await wait_running(env, row.id)
    manual_event(env)
    assert (await d.tick()).stops == ()
    await asyncio.wait_for(env.svc._tasks[row.id], 30)
    done = env.svc.get(row.id)
    assert done.exit_reason == "completed" and done.kept_going_at is not None


async def test_activity_before_a_run_started_does_not_mark_it(env: Env, paths: Paths) -> None:
    d = dispatcher(env, paths)
    env.runtime.line_delay = 0.02
    env.runtime.agents.append(slow_agent)
    manual_event(env, -timedelta(minutes=2))
    row = await env.svc.start("demo", "T-001")
    await wait_running(env, row.id)
    await d.tick()
    assert d.status.activity is not None and d.status.activity.active
    assert env.svc.get(row.id).kept_going_at is None
    await asyncio.wait_for(env.svc._tasks[row.id], 30)


async def test_pause_stops_runs_and_blocks_new_ones_until_resumed(env: Env, paths: Paths) -> None:
    d = dispatcher(env, paths)
    env.runtime.line_delay = 0.05
    env.runtime.agents.append(slow_agent)
    row = await env.svc.start("demo", "T-001")
    await wait_running(env, row.id)
    await d.pause(timedelta(hours=3), "meeting")
    await asyncio.wait_for(env.svc._tasks[row.id], 30)
    done = env.svc.get(row.id)
    assert done.exit_reason == "paused" and done.state == "awaiting_feedback"
    assert any(p.startswith("Surplus is paused") for p in env.svc.preflight("demo", "T-001").problems)
    with pytest.raises(PreflightError, match="resume first"):
        await env.svc.start("demo", "T-001")
    assert await d.resume()
    assert not any("paused" in p for p in env.svc.preflight("demo", "T-001").problems)
    # an expired pause needs no resume
    await d.pause(timedelta(minutes=30))
    env.clock.advance(timedelta(minutes=31))
    assert not any("paused" in p for p in env.svc.preflight("demo", "T-001").problems)


async def test_circuit_breaker_pauses_the_project_after_three_failures(env: Env, paths: Paths) -> None:
    d = dispatcher(env, paths)
    with env.sm.begin() as s:
        for _ in range(3):
            s.add(
                RunRow(
                    project_id="demo",
                    task_id="T-001",
                    state="failed",
                    model="sonnet",
                    max_turns=10,
                    created_at=T0,
                    updated_at=T0,
                )
            )
    await d.tick()
    assert env.projects.snapshot("demo").meta.status is repo.ProjectStatus.PAUSED  # type: ignore[union-attr]
    assert d.status.tripped == ["demo"]
    # The user resumes the project: the same failures do not trip it again.
    _, h = repo.ProjectFiles(env.folder).read(repo.DocName.PROJECT)
    env.projects.update_settings("demo", {"status": "active"}, h)
    await d.tick()
    assert env.projects.snapshot("demo").meta.status is repo.ProjectStatus.ACTIVE  # type: ignore[union-attr]
    assert d.status.tripped == []  # and the dashboard stops asking for it
