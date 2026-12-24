# ruff: noqa: F811 - the run fixtures (`env`) are imported from test_runner_service
"""One short message when Claude reports no reset time after a reset (ADR 0040). FakeClaude only: no quota."""

from __future__ import annotations

import json
import sys
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import select
from test_autopilot import FakePlanner, settle, turn_on
from test_guard_rails import manual_event
from test_runner_service import Env, env, git_identity, hello_agent  # noqa: F401 - fixtures
from typer.testing import CliRunner

from surplus import preferences
from surplus.clock import FakeClock
from surplus.collector.service import Collector
from surplus.collector.sources.message import MESSAGE, MessageError, send_message
from surplus.collector.sources.probe import ProbeError
from surplus.config import Paths, Settings
from surplus.db.models import UsageEventRow
from surplus.dispatcher import Dispatcher
from surplus.domain.models import (
    LimitReading,
    ReadingSource,
    ResetMessage,
    TokenCounts,
    UsageEvent,
    UsageSnapshot,
    UsageSourceKind,
)
from surplus.optimizer import control
from surplus.projects import repo

from conftest import FIXTURES

# ------------------------------------------------------------------ the CLI call


@pytest.fixture
def fake_cli(tmp_path: Path) -> str:
    script = tmp_path / "claude"
    script.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{FIXTURES / "fake_claude.py"}" "$@"\n')
    script.chmod(0o755)
    return str(script)


async def test_message_is_minimal_and_returns_reset_times_and_usage(
    fake_cli: str, clock: FakeClock, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dump = tmp_path / "call.json"
    monkeypatch.setenv("FAKE_CLAUDE_ARGS", str(dump))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "not-a-key")  # would bill the message to an API account
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "not-a-token")
    got = await send_message(fake_cli, tmp_path / "empty", clock, timeout=10)

    assert {r.bucket for r in got.readings} == {"five_hour", "seven_day"}
    assert all(r.resets_at is not None and r.source is ReadingSource.STREAM for r in got.readings)
    (event,) = got.usage
    assert event.is_agent and event.ts == clock.now() and event.tokens.output == 4

    call = json.loads(dump.read_text())
    argv = call["argv"]
    assert call["prompt"] == MESSAGE and call["keys"] == []
    assert argv[argv.index("--model") + 1] == "haiku" and argv[argv.index("--max-turns") + 1] == "1"
    assert argv[argv.index("--tools") + 1] == ""
    # A saved session would be read back as the user working, and hold back the runs it is for.
    assert "--no-session-persistence" in argv and "--restricted" in argv


@pytest.mark.parametrize(
    ("mode", "error"), [("exit", "login"), ("refused", "hit your limit"), ("hang", "no answer within")]
)
async def test_message_failures(
    fake_cli: str, clock: FakeClock, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str, error: str
) -> None:
    monkeypatch.setenv("FAKE_CLAUDE_MODE", mode)
    with pytest.raises(MessageError, match=error):
        await send_message(fake_cli, tmp_path, clock, timeout=1 if mode == "hang" else 10)


# ------------------------------------------------------------------ when it is sent


class FakeClaude:
    """The subscription: after a reset the 5-hour window is closed until a message opens it."""

    def __init__(self, clock: FakeClock) -> None:
        self.clock = clock
        self.opened_at: datetime | None = None
        self.week_used = 5.0
        self.probes = self.messages = 0
        self.subscription: str | None = "pro"
        self.probe_fails = False
        self.probe_lags = False  # the probe does not show the new window yet
        self.message_error: str | None = None

    def _five(self, source: ReadingSource) -> LimitReading:
        reset = None if self.opened_at is None else self.opened_at + timedelta(hours=5)
        if source is ReadingSource.PROBE and self.probe_lags:
            reset = None
        return LimitReading(
            ts=self.clock.now(), bucket="five_hour", used_pct=0, resets_at=reset, source=source
        )

    async def probe(self) -> UsageSnapshot:
        self.probes += 1
        self.clock.advance(timedelta(seconds=4))
        if self.probe_fails:
            raise ProbeError("no network")
        now = self.clock.now()
        week = LimitReading(
            ts=now,
            bucket="seven_day",
            used_pct=self.week_used,
            resets_at=now + timedelta(days=3),
            source=ReadingSource.PROBE,
        )
        return UsageSnapshot(
            ts=now, subscription_type=self.subscription, readings=[self._five(ReadingSource.PROBE), week]
        )

    async def message(self) -> ResetMessage:
        self.messages += 1
        self.clock.advance(timedelta(seconds=3))
        if self.message_error:
            raise MessageError(self.message_error)
        self.opened_at = self.clock.now()
        event = UsageEvent(
            message_id=f"msg-{self.messages}",
            ts=self.clock.now(),
            source=UsageSourceKind.AGENT,
            session_id="s",
            model="claude-haiku-5-5",
            tokens=TokenCounts(input=2, output=4),
            is_agent=True,
        )
        return ResetMessage(readings=[self._five(ReadingSource.STREAM)], usage=[event])


class Planner(FakePlanner):
    """Like the live plan: there is none while the 5-hour window has no reset time."""

    def __init__(self, col: Callable[[], Collector]) -> None:
        super().__init__(20.0)
        self.col = col

    def current(self, agents_running: bool = False):  # type: ignore[no-untyped-def]
        five = next(r for r in self.col().latest() if r.bucket == "five_hour")
        self.allowed = None if five.resets_at is None else 20.0
        return super().current(agents_running)


async def after_reset(e: Env, paths: Paths) -> tuple[Dispatcher, FakeClaude, Collector]:
    """Automatic runs are on, and a probe just found the 5-hour window reset and closed."""
    claude = FakeClaude(e.clock)
    col = Collector(e.sm, paths, Settings(), e.clock, e.bus, claude.probe, claude.message)
    planner = Planner(lambda: col)
    d = Dispatcher(e.sm, e.clock, e.bus, col, e.svc, e.projects, 1, planner)  # type: ignore[arg-type]
    turn_on(e)
    e.clock.advance(timedelta(hours=2, minutes=3))
    await col.probe_once()
    claude.probes = 0
    return d, claude, col


async def test_a_reset_no_longer_stops_automatic_runs(env: Env, paths: Paths) -> None:
    d, claude, col = await after_reset(env, paths)
    env.runtime.agents.append(hello_agent())
    decision = await d.loop_tick()
    assert claude.messages == 1
    assert "started r1 on demo/T-001" in decision.reason
    five = next(r for r in col.latest() if r.bucket == "five_hour")
    assert claude.opened_at and five.resets_at == claude.opened_at + timedelta(hours=5)
    with env.sm() as s:
        event = s.scalars(select(UsageEventRow)).one()
        assert event.is_agent  # Surplus's own spend
        assert preferences.last_reset_message(s)[1] is None
    assert col.activity().active is False  # it does not look like the user
    await settle(env)


async def test_a_page_load_never_sends_one(env: Env, paths: Paths) -> None:
    d, claude, _ = await after_reset(env, paths)
    await d.tick()
    assert (claude.probes, claude.messages) == (0, 0)


@pytest.mark.parametrize("state", ["auto off", "paused", "quiet", "active", "no task", "week at target"])
async def test_sent_also_when_no_automatic_run_could_start(env: Env, paths: Paths, state: str) -> None:
    """The user wants a reset time after every reset (r53 Q1 and Q2), whatever the agents may do."""
    d, claude, col = await after_reset(env, paths)
    with env.sm.begin() as s:
        if state == "auto off":
            preferences.set_auto_runs(s, False)
        if state == "paused":
            control.set_pause(s, env.clock.now(), None)
        if state == "quiet":
            preferences.set_quiet_hours(s, "mon-sun 00:00-24:00")
    if state == "active":
        manual_event(env)
    if state == "no task":
        _, h = repo.ProjectFiles(env.folder).read(repo.DocName.BACKLOG)
        env.projects.update_task("demo", "T-001", h, done=True)
    if state == "week at target":
        claude.week_used = 95
    await d.loop_tick()
    assert claude.messages == 1
    five = next(r for r in col.latest() if r.bucket == "five_hour")
    assert claude.opened_at and five.resets_at == claude.opened_at + timedelta(hours=5)
    await d.loop_tick()
    assert claude.messages == 1
    assert env.svc.active_runs() == []  # it only asks for the time: the guard rails still hold the runs


async def test_every_reset_gets_its_own_message(env: Env, paths: Paths) -> None:
    d, claude, col = await after_reset(env, paths)
    with env.sm.begin() as s:
        preferences.set_auto_runs(s, False)
    await d.loop_tick()
    assert claude.messages == 1
    env.clock.advance(timedelta(hours=5, minutes=3))
    claude.opened_at = None  # that window ended too
    await col.probe_once()
    await d.loop_tick()
    assert claude.messages == 2


async def test_at_most_one_an_hour_when_it_does_not_help(env: Env, paths: Paths) -> None:
    d, claude, _ = await after_reset(env, paths)
    with env.sm.begin() as s:
        preferences.set_auto_runs(s, False)
    claude.message_error = "overloaded"
    for _ in range(11):  # 55 minutes
        await d.loop_tick()
        env.clock.advance(timedelta(minutes=5))
    assert claude.messages == 1
    env.clock.advance(timedelta(minutes=5))
    await d.loop_tick()
    assert claude.messages == 2


@pytest.mark.parametrize("blocker", ["switched off", "week used up"])
async def test_nothing_is_sent(env: Env, paths: Paths, blocker: str) -> None:
    d, claude, col = await after_reset(env, paths)
    if blocker == "switched off":
        with env.sm.begin() as s:
            preferences.set_reset_message(s, False)
    else:
        claude.week_used = 100  # Claude would refuse the message or bill it as extra usage
        await col.probe_once()
        claude.probes = 0
    await d.loop_tick()
    assert (claude.probes, claude.messages) == (0, 0)


async def test_switched_off_during_the_check_sends_nothing(env: Env, paths: Paths) -> None:
    d, claude, col = await after_reset(env, paths)

    async def probe() -> UsageSnapshot:
        with env.sm.begin() as s:
            preferences.set_reset_message(s, False)
        return await claude.probe()

    col._probe = probe
    await d.loop_tick()
    assert (claude.probes, claude.messages) == (1, 0)


async def test_nothing_is_sent_when_the_probe_already_knows(env: Env, paths: Paths) -> None:
    """The user (or a chat) sent a message since the last probe."""
    d, claude, _ = await after_reset(env, paths)
    claude.opened_at = env.clock.now()
    env.runtime.agents.append(hello_agent())
    decision = await d.loop_tick()
    assert claude.messages == 0 and "started r1" in decision.reason
    await settle(env)


@pytest.mark.parametrize("why", ["probe fails", "no subscription"])
@pytest.mark.parametrize("auto", [True, False])
async def test_an_unconfirmed_need_sends_nothing(env: Env, paths: Paths, why: str, auto: bool) -> None:
    """An API-key login has no windows to open: a message there would cost money and change nothing."""
    d, claude, _ = await after_reset(env, paths)
    with env.sm.begin() as s:
        preferences.set_auto_runs(s, auto)
    claude.probe_fails = why == "probe fails"
    claude.subscription = None
    await d.loop_tick()
    await d.loop_tick()
    assert (claude.probes, claude.messages) == (1, 0)  # nor is the check repeated on every tick
    env.clock.advance(timedelta(minutes=5))
    await d.loop_tick()
    assert (claude.probes, claude.messages) == (2, 0)


async def test_a_failed_message_is_not_repeated_within_the_hour(env: Env, paths: Paths) -> None:
    d, claude, _ = await after_reset(env, paths)
    claude.message_error = "overloaded"
    await d.loop_tick()
    with env.sm() as s:
        assert preferences.last_reset_message(s)[1] == "overloaded"
    env.clock.advance(timedelta(minutes=30))
    # A restarted Surplus remembers it too.
    col = Collector(env.sm, paths, Settings(), env.clock, env.bus, claude.probe, claude.message)
    assert await col.ask_reset_time() is False and claude.messages == 1
    env.clock.advance(timedelta(minutes=31))
    claude.message_error = None
    assert await col.ask_reset_time() is True and claude.messages == 2
    with env.sm() as s:
        assert preferences.last_reset_message(s)[1] is None


async def test_the_answer_fills_in_what_the_probe_does_not_show_yet(env: Env, paths: Paths) -> None:
    d, claude, col = await after_reset(env, paths)
    claude.probe_lags = True
    env.runtime.agents.append(hello_agent())
    await d.loop_tick()
    five = next(r for r in col.latest() if r.bucket == "five_hour")
    assert five.source is ReadingSource.STREAM and five.resets_at is not None
    await settle(env)


def test_cli_switch(paths: Paths, monkeypatch: pytest.MonkeyPatch) -> None:
    from surplus.cli import app

    monkeypatch.setenv("SURPLUS_DATA_DIR", str(paths.data_dir))
    monkeypatch.setenv("SURPLUS_CONFIG_DIR", str(paths.config_dir))
    run = CliRunner().invoke
    by_default = run(app, ["reset-message"]).output
    assert "one short Haiku message" in by_default and "also when automatic runs are off" in by_default
    assert "never sends" in run(app, ["reset-message", "off"]).output
    assert "never sends" in run(app, ["reset-message"]).output
    assert run(app, ["reset-message", "maybe"]).exit_code != 0
