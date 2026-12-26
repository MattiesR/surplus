# ruff: noqa: F811 - the run fixtures (`env`) are imported from test_runner_service
"""The Telegram bot (Phase 6, ADR 0026): pairing, authorisation, reports, buttons, commands. No network."""

from __future__ import annotations

import asyncio
import json
import stat
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from test_runner_service import Env, env, git_identity, hello_agent, run_to_end  # noqa: F401 - fixtures
from typer.testing import CliRunner

from surplus.api.app import create_app
from surplus.api.auth import load_or_create_token
from surplus.cli import app as cli_app
from surplus.collector.service import Collector
from surplus.config import Paths, Settings
from surplus.dispatcher import Dispatcher
from surplus.domain.events import Event
from surplus.inbox import Inbox
from surplus.notify import messages as msg
from surplus.notify import pairing, ping
from surplus.notify.telegram import TelegramBot
from surplus.notify.telegram_api import Button, HttpTelegramApi, TelegramError
from surplus.optimizer import control
from surplus.optimizer.selection import idle
from surplus.projects import repo
from surplus.secrets import parse_env, write_secret

OWNER = 4242
STRANGER = 6666
TOKEN = "123456789:" + "A" * 35


class FakeApi:
    def __init__(self) -> None:
        self.sent: list[tuple[int, str, list[list[Button]] | None]] = []
        self.toasts: list[tuple[str, str]] = []
        self.cleared: list[int] = []
        self.edited: list[tuple[int, list[list[Button]]]] = []

    async def get_updates(self, offset: int | None, timeout: int) -> list[dict[str, Any]]:
        return []

    async def send_message(self, chat_id: int, text: str, buttons: list[list[Button]] | None = None) -> int:
        self.sent.append((chat_id, text, buttons))
        return 1000 + len(self.sent)

    async def answer_callback(self, callback_id: str, text: str = "") -> None:
        self.toasts.append((callback_id, text))

    async def set_buttons(self, chat_id: int, message_id: int, buttons: list[list[Button]]) -> None:
        if buttons:
            self.edited.append((message_id, buttons))
        else:
            self.cleared.append(message_id)

    def data(self, i: int = -1) -> list[str]:
        buttons = self.sent[i][2] or []
        return [b.data for row in buttons for b in row]


def message(
    text: str, chat: int = OWNER, user: int = OWNER, kind: str = "private", reply_to: int | None = None
):  # type: ignore[no-untyped-def]
    m: dict[str, Any] = {
        "message_id": 1,
        "chat": {"id": chat, "type": kind},
        "from": {"id": user, "first_name": "Me"},
        "text": text,
    }
    if reply_to is not None:
        m["reply_to_message"] = {"message_id": reply_to}
    return {"update_id": 1, "message": m}


def button(data: str, message_id: int = 7, chat: int = OWNER, user: int = OWNER) -> dict[str, Any]:
    return {
        "update_id": 2,
        "callback_query": {
            "id": "cb1",
            "from": {"id": user},
            "message": {"message_id": message_id, "chat": {"id": chat, "type": "private"}},
            "data": data,
        },
    }


def make_bot(e: Env, paths: Paths) -> tuple[TelegramBot, FakeApi, Dispatcher, Inbox]:
    inbox = Inbox(e.sm, e.clock, e.bus, e.projects)
    col = Collector(e.sm, paths, Settings(), e.clock, e.bus)
    d = Dispatcher(e.sm, e.clock, e.bus, col, e.svc, e.projects, 1, None, inbox)
    bot = TelegramBot(e.sm, e.clock, e.bus, lambda: TOKEN, e.svc, inbox, e.projects, d, col)
    return bot, FakeApi(), d, inbox


def pair(e: Env, user: int = OWNER) -> None:
    with e.sm.begin() as s:
        code = pairing.issue_code(s, e.clock.now())
        assert pairing.redeem(s, e.clock.now(), code.code, user, user, "me")


# ------------------------------------------------------------------ pure parts


def test_callback_data_round_trips_and_rejects_the_rest() -> None:
    assert msg.parse_callback("m:17") == msg.Callback("merge_ask", run_id=17)
    assert msg.parse_callback("dc:3:1700000000") == msg.Callback("discard", run_id=3, expires=1700000000)
    assert msg.parse_callback("q:5:Q2:1") == msg.Callback("answer", run_id=5, question="Q2", option=1)
    assert msg.parse_callback("q:5:Q2:s") == msg.Callback("answer", run_id=5, question="Q2", option=None)
    assert msg.parse_callback("pa:surplus:T-027") == msg.Callback("accept", project="surplus", task="T-027")
    assert msg.parse_callback("r:17:g") == msg.Callback("rate", run_id=17, rating="good")
    assert msg.parse_callback("r:17:b") == msg.Callback("rate", run_id=17, rating="bad")
    assert msg.parse_callback("c:review") == msg.Callback("command", command="review")
    for bad in ("c:rm", "m:x", "pa:../x:T-1", "q:1:Q1:9x", "mc:1", "r:1:x", "r:1", "", "merge 1"):
        assert msg.parse_callback(bad) is None
    assert msg.parse_command("/pause@SurplusBot 3h") == ("pause", "3h")
    assert msg.parse_command("hello") is None


def test_every_button_fits_telegrams_64_bytes() -> None:
    now = datetime(2026, 12, 16, tzinfo=UTC)
    rows = [
        *msg.run_buttons(999_999_999, True, "bad", waiting=True),
        *msg.confirm_buttons("merge", 999_999_999, now),
        *msg.question_buttons(999_999_999, "Q999", tuple("abcdef")),
        *msg.idle_buttons(3, 4, 5),
    ]
    rows += msg.accept_buttons("p" * 40, "T-99999") or []
    for row in rows:
        for b in row:
            assert len(b.data.encode()) <= 64 and msg.parse_callback(b.data) is not None, b.data
    assert msg.accept_buttons("p" * 60, "T-1") is None  # too long: listed, but accepted in the dashboard


def test_confirmation_expires_after_five_minutes() -> None:
    now = datetime(2026, 12, 16, 12, tzinfo=UTC)
    [[b]] = msg.confirm_buttons("merge", 4, now)
    cb = msg.parse_callback(b.data)
    assert cb is not None and cb.kind == "merge"
    assert msg.confirm_valid(cb, now + timedelta(minutes=4, seconds=59))
    assert not msg.confirm_valid(cb, now + timedelta(minutes=5))


def test_idle_summary_counts_what_the_user_can_unblock() -> None:
    skipped = [
        ("s/T-1", "a run of it waits for your review"),
        ("s/T-2", "a run of it waits for your review"),
        ("s/T-3", "waits for your answer to a question"),
        ("s/T-4", "needs 15 pp, 4.0 available"),
    ]
    i = idle(skipped, proposed=17)
    assert (i.review, i.answer, i.too_large, i.proposed) == (2, 1, 1, 17) and i.user_can_unblock
    assert i.describe() == (
        "nothing to run: 2 tasks wait for your review of a run; 1 task waits for an answer; "
        "17 proposed tasks wait for you to accept them; 1 task too large for the room"
    )
    assert idle([], 0).describe() == "nothing to run: no open tasks" and not idle([], 0).user_can_unblock


# ------------------------------------------------------------------ pairing


def test_pairing_code_is_single_use_expires_and_burns_after_five_tries(env: Env) -> None:
    now = env.clock.now()
    with env.sm.begin() as s:
        code = pairing.issue_code(s, now)
        assert not pairing.redeem(s, now + timedelta(minutes=10), code.code, 1, 1, "x")  # expired
        code = pairing.issue_code(s, now)
        for _ in range(4):
            assert not pairing.redeem(s, now, "WRONGONE", 1, 1, "x")
        assert pairing.redeem(s, now, code.code.lower(), 1, 2, "x")  # the 5th try, right; case-insensitive
        assert pairing.paired(s) == pairing.Paired(1, 2, "x", now)
        assert not pairing.redeem(s, now, code.code, 3, 3, "y")  # single use
        code = pairing.issue_code(s, now)
        for _ in range(5):
            assert not pairing.redeem(s, now, "WRONGONE", 3, 3, "y")
        assert not pairing.redeem(s, now, code.code, 3, 3, "y")  # burnt
        assert pairing.paired(s) is not None and pairing.paired(s).chat_id == 1  # type: ignore[union-attr]
        assert pairing.unpair(s) and pairing.paired(s) is None


async def test_unpaired_bot_pairs_only_from_a_private_chat(env: Env, paths: Paths) -> None:
    bot, api, _, _ = make_bot(env, paths)
    await bot.handle_update(api, message("/status"))  # not paired: ignored
    await bot.handle_update(api, message("/start", chat=-100, kind="group"))
    assert api.sent == []
    await bot.handle_update(api, message("/start"))
    assert "/pair" in api.sent[-1][1]
    with env.sm.begin() as s:
        code = pairing.issue_code(s, env.clock.now())
    await bot.handle_update(api, message(f"/pair {code.code}", chat=-100, kind="group"))
    await bot.handle_update(api, message("/pair NOPENOPE"))
    assert "wrong or expired" in api.sent[-1][1]
    await bot.handle_update(api, message(f"/pair {code.code}"))
    assert api.sent[-1][1].startswith("Paired.")
    with env.sm() as s:
        assert pairing.paired(s) is not None


async def test_after_pairing_everyone_else_is_ignored(env: Env, paths: Paths) -> None:
    bot, api, _, _ = make_bot(env, paths)
    pair(env)
    with env.sm.begin() as s:
        code = pairing.issue_code(s, env.clock.now())
    for upd in (
        message("/status", chat=STRANGER, user=STRANGER),
        message(f"/pair {code.code}", chat=STRANGER, user=STRANGER),
        message("/pause 3h", chat=OWNER, user=STRANGER),  # someone else in the owner's chat id
        button("c:status", chat=STRANGER, user=STRANGER),
        button("c:status", chat=OWNER, user=STRANGER),
    ):
        await bot.handle_update(api, upd)
    assert api.sent == [] and api.toasts == []
    with env.sm() as s:
        assert control.get_pause(s, env.clock.now()) is None
        assert pairing.paired(s).user_id == OWNER  # type: ignore[union-attr]


# ------------------------------------------------------------------ reports, buttons, commands


async def test_run_report_question_answer_and_merge_with_confirmation(env: Env, paths: Paths) -> None:
    bot, api, _, inbox = make_bot(env, paths)
    pair(env)
    env.runtime.agents.append(hello_agent())
    run = await run_to_end(env)
    await bot.on_event(api, Event("run.reported", {"id": run.id, "project_id": "demo"}))
    report, question = api.sent[-2], api.sent[-1]
    assert report[1].startswith("r1 · Demo · T-001 Say hello") and "1 question below" in report[1]
    assert api.data(-2) == ["r:1:g", "r:1:b", "m:1", "d:1"]
    assert "Greet in Dutch too?" in question[1] and "Recommended: B" in question[1]
    assert api.data(-1) == ["q:1:Q1:0", "q:1:Q1:1", "q:1:Q1:s"]

    await bot.handle_update(api, button("q:1:Q1:1"))
    assert inbox.pending() == [] and "Saved r1 Q1: B no" in api.sent[-1][1]
    assert api.cleared == [7]
    text, _ = repo.ProjectFiles(env.folder).read(repo.DocName.DECISIONS)
    assert "**Answer:** B no" in text
    await bot.handle_update(api, button("q:1:Q1:0"))
    assert api.toasts[-1][1] == "Already answered."

    await bot.handle_update(api, button("m:1"))  # asks first, changes nothing
    assert env.svc.get(run.id).state == "awaiting_feedback" and "Merge r1" in api.sent[-1][1]
    [confirm] = api.data()
    env.clock.advance(timedelta(minutes=6))
    await bot.handle_update(api, button(confirm))
    assert "expired" in api.toasts[-1][1] and env.svc.get(run.id).state == "awaiting_feedback"

    await bot.handle_update(api, button("m:1"))
    await bot.handle_update(api, button(api.data()[0]))
    merged = env.svc.get(run.id)
    assert (merged.state, merged.resolution) == ("done", "merged")
    assert (env.folder / "hello.txt").exists() and api.sent[-1][1].startswith("Merged r1")
    await bot.handle_update(api, button("d:1"))
    assert "already merged" in api.toasts[-1][1]
    [(_, left)] = api.edited  # nothing left to decide, but the report can still be rated
    assert [b.data for row in left for b in row] == ["r:1:g", "r:1:b"]


async def test_rating_a_run_from_its_report(env: Env, paths: Paths) -> None:
    bot, api, _, _ = make_bot(env, paths)
    pair(env)
    env.runtime.agents.append(hello_agent())
    run = await run_to_end(env)

    await bot.handle_update(api, button("r:1:g", user=STRANGER, chat=STRANGER))
    assert env.svc.get(run.id).rating is None and api.toasts == []

    await bot.handle_update(api, button("r:1:g"))
    row = env.svc.get(run.id)
    assert (row.rating, row.state) == ("good", "awaiting_feedback")  # a rating decides nothing else
    assert api.toasts[-1][1] == "Rated r1 👍 Good."
    assert [[b.text for b in r] for r in api.edited[-1][1]] == [["👍 Good ✓", "👎 Bad"], ["Merge", "Discard"]]
    await bot.handle_update(api, button("r:1:g"))  # Telegram refuses an edit that changes nothing
    assert len(api.edited) == 1 and api.toasts[-1][1] == "Rated r1 👍 Good."

    await bot.handle_update(api, message("/review"))
    assert "rated 👍 Good" in api.sent[-1][1]
    await env.svc.discard(run.id)
    await bot.handle_update(api, button("r:1:b"))  # a change of mind, after the decision
    assert env.svc.get(run.id).rating == "bad"
    assert [[b.text for b in r] for r in api.edited[-1][1]] == [["👍 Good", "👎 Bad ✓"]]

    await bot.handle_update(api, message("/digest"))
    assert "Your ratings: 👍 0 · 👎 1." in api.sent[-1][1]
    await bot.handle_update(api, button("r:99:g"))
    assert "no longer exists" in api.toasts[-1][1]


def test_digest_counts_ratings_only_when_there_are_any() -> None:
    now = datetime(2026, 12, 16, 8, tzinfo=UTC)
    d = msg.DigestView(
        day=now,
        finished=4,
        merged=2,
        waiting=2,
        failed=0,
        spent_pct=9.0,
        week_used=None,
        week_reset=None,
        agent_room=None,
        review=2,
        questions=0,
        proposed=0,
    )
    assert "ratings" not in msg.digest_text(d, now)
    rated = msg.digest_text(replace(d, good=2, bad=1), now)
    assert "Your ratings: 👍 2 · 👎 1 · 1 not rated." in rated


async def test_a_text_reply_answers_the_question(env: Env, paths: Paths) -> None:
    bot, api, _, inbox = make_bot(env, paths)
    pair(env)
    env.runtime.agents.append(hello_agent())
    await run_to_end(env)
    await bot.handle_update(api, message("/inbox"))
    question_message = 1000 + len(api.sent)
    await bot.handle_update(api, message("Only in the README", reply_to=question_message))
    assert inbox.pending() == [] and "Saved r1 Q1: Only in the README" in api.sent[-1][1]
    await bot.handle_update(api, message("random text"))
    assert "/help" in api.sent[-1][1]


async def test_discard_needs_confirmation_too(env: Env, paths: Paths) -> None:
    bot, api, _, _ = make_bot(env, paths)
    pair(env)
    env.runtime.agents.append(hello_agent())
    run = await run_to_end(env)
    await bot.handle_update(api, message("/review"))
    assert api.data() == ["r:1:g", "r:1:b", "m:1", "d:1"]
    await bot.handle_update(api, button("d:1"))
    assert env.svc.get(run.id).state == "awaiting_feedback"
    await bot.handle_update(api, button(api.data()[0]))
    assert env.svc.get(run.id).resolution == "discarded"


async def test_pause_resume_and_status(env: Env, paths: Paths) -> None:
    bot, api, _, _ = make_bot(env, paths)
    pair(env)
    await bot.handle_update(api, message("/pause"))  # 3 h by default
    with env.sm() as s:
        p = control.get_pause(s, env.clock.now())
    assert p is not None and p.until == env.clock.now() + timedelta(hours=3) and "Telegram" in p.reason
    await bot.handle_update(api, message("/pause soon"))
    assert "Try /pause 3h" in api.sent[-1][1]
    await bot.handle_update(api, message("/status"))
    assert "5-hour window: 10% used" in api.sent[-1][1] and "Paused" in api.sent[-1][1]
    await bot.handle_update(api, message("/resume"))
    assert api.sent[-1][1] == "Resumed."
    with env.sm() as s:
        assert control.get_pause(s, env.clock.now()) is None


async def test_accept_a_proposed_task(env: Env, paths: Paths) -> None:
    bot, api, _, _ = make_bot(env, paths)
    pair(env)
    _, h = repo.ProjectFiles(env.folder).read(repo.DocName.BACKLOG)
    env.projects.add_task("demo", h, "Add a goodbye", priority=2, size=None, acceptance=None, proposed=True)
    await bot.handle_update(api, message("/proposals"))
    assert "Demo · T-002" in api.sent[-1][1] and api.data() == ["pa:demo:T-002"]
    await bot.handle_update(api, button("pa:demo:T-002"))
    assert "Accepted T-002" in api.toasts[-1][1]
    assert env.projects.proposed() == []
    await bot.handle_update(api, button("pa:demo:T-002"))
    assert "not a proposal" in api.sent[-1][1]


async def test_idle_alert_only_when_the_user_can_help_and_at_most_every_six_hours(
    env: Env, paths: Paths
) -> None:
    bot, api, _, _ = make_bot(env, paths)
    data = {"allowed_now": 12.5, "review": 2, "answer": 0, "proposed": 5, "user_can_unblock": True}
    await bot.on_event(api, Event("dispatcher.idle", data))  # not paired: silent
    assert api.sent == []
    pair(env)
    await bot.on_event(
        api, Event("dispatcher.idle", {**data, "review": 0, "proposed": 0, "user_can_unblock": False})
    )
    assert api.sent == []
    await bot.on_event(api, Event("dispatcher.idle", data))
    assert "Agents are idle" in api.sent[-1][1] and api.data() == ["c:review", "c:proposals"]
    env.clock.advance(timedelta(hours=5))
    await bot.on_event(api, Event("dispatcher.idle", data))
    assert len(api.sent) == 1
    env.clock.advance(timedelta(hours=1))
    await bot.on_event(api, Event("dispatcher.idle", data))
    assert len(api.sent) == 2


async def test_the_dispatcher_reports_idle_with_counts(env: Env, paths: Paths) -> None:
    from test_autopilot import make, turn_on

    d, _ = make(env, paths, allowed=20.0)
    turn_on(env)
    env.runtime.agents.append(hello_agent())
    run = await run_to_end(env)  # its report proposes a task and asks Q1
    Inbox(env.sm, env.clock, env.bus, env.projects).answer("demo", run.id, "Q1", "B")
    _, h = repo.ProjectFiles(env.folder).read(repo.DocName.BACKLOG)
    env.projects.update_task("demo", "T-001", h, done=False)  # open again, but its run waits for review
    assert len(env.projects.proposed()) == 1
    async with env.bus.subscribe() as q:
        decision = await d.loop_tick()
        events = [q.get_nowait() for _ in range(q.qsize())]
    assert decision.reason.endswith(
        "nothing to run: 1 task waits for your review of a run; 1 proposed task waits for you to accept them"
    )
    [ev] = [e for e in events if e.type == "dispatcher.idle"]
    counts = {"review": 1, "answer": 0, "proposed": 1, "after": 0}
    assert ev.data == {"allowed_now": 20.0, **counts, "user_can_unblock": True}


# ------------------------------------------------------------------ the HTTP client and the secret


async def test_http_client_never_puts_the_token_in_errors() -> None:
    def fail(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"cannot reach {request.url}")

    api = HttpTelegramApi(TOKEN, httpx.AsyncClient(transport=httpx.MockTransport(fail)))
    with pytest.raises(TelegramError) as info:
        await api.get_updates(None, 1)
    assert TOKEN not in str(info.value) and info.value.__cause__ is None

    seen: list[httpx.Request] = []

    def ok(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path.endswith("/getUpdates"):
            return httpx.Response(409, json={"ok": False, "description": "Conflict: another poller"})
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 55}})

    api = HttpTelegramApi(TOKEN, httpx.AsyncClient(transport=httpx.MockTransport(ok)))
    assert await api.send_message(1, "x" * 5000, [[Button("Merge", "m:1")]]) == 55
    body = json.loads(seen[-1].read())
    assert body["reply_markup"] == {"inline_keyboard": [[{"text": "Merge", "callback_data": "m:1"}]]}
    assert len(body["text"]) == 4000 and TOKEN not in str(seen[-1].headers)
    with pytest.raises(TelegramError, match="Conflict") as info:
        await api.get_updates(3, 1)
    assert TOKEN not in str(info.value)


def test_write_secret_keeps_other_lines_and_is_owner_only(tmp_path: Path) -> None:
    f = tmp_path / "secrets.env"
    f.write_text("# mine\nCLAUDE_CODE_OAUTH_TOKEN=abc\nTELEGRAM_BOT_TOKEN=old\n")
    write_secret(f, "TELEGRAM_BOT_TOKEN", TOKEN)
    assert parse_env(f.read_text()) == {"CLAUDE_CODE_OAUTH_TOKEN": "abc", "TELEGRAM_BOT_TOKEN": TOKEN}
    assert "# mine" in f.read_text() and stat.S_IMODE(f.stat().st_mode) == 0o600
    with pytest.raises(ValueError, match="one line"):
        write_secret(f, "TELEGRAM_BOT_TOKEN", "a\nB=c")


def test_api_pairing_endpoints(paths: Paths) -> None:
    app = create_app(paths, Settings(), background=False)
    token = load_or_create_token(paths.api_token_file)
    with TestClient(app, base_url="http://127.0.0.1:8765", headers={"Authorization": f"Bearer {token}"}) as c:
        assert c.get("/api/telegram").json() == {"token_set": False, "connected": False, "paired": None}
        code = c.post("/api/telegram/pair").json()
        assert len(code["code"]) == 8
        bot: TelegramBot = app.state.telegram
        with bot.sm.begin() as s:
            assert pairing.redeem(s, bot.clock.now(), code["code"], 1, 1, "me")
        assert c.get("/api/telegram").json()["paired"]["name"] == "me"
        assert c.delete("/api/telegram/pair").json()["paired"] is None


# ------------------------------------------------------------------ the clock: digest, reminders, stale readings


def test_schedule_rules() -> None:
    from surplus.notify import schedule

    assert schedule.parse_time("8:05").strftime("%H:%M") == "08:05"
    for bad in ("24:00", "8", "08:60", "noon"):
        with pytest.raises(ValueError, match="24-hour"):
            schedule.parse_time(bad)
    at = schedule.parse_time("08:00")
    day = datetime(2026, 12, 16, 8, 0, tzinfo=UTC)
    assert schedule.digest_due(day, at, None)
    assert schedule.digest_due(day + timedelta(minutes=119), at, None)
    assert not schedule.digest_due(day + timedelta(hours=2), at, None)  # a late start skips today's digest
    assert not schedule.digest_due(day - timedelta(minutes=1), at, None)
    assert not schedule.digest_due(day, at, day.date())  # once a day
    assert not schedule.digest_due(day, None, None)

    now = day
    pending = [
        ("a", now - timedelta(days=2)),
        ("a", now - timedelta(days=1)),
        ("b", now - timedelta(hours=3)),
    ]
    [r] = schedule.reminders_due(pending, {}, now)
    assert (r.project_id, r.count, r.oldest) == ("a", 2, now - timedelta(days=2))  # b is too new
    assert schedule.reminders_due(pending, {"a": now - timedelta(hours=23)}, now) == []
    assert schedule.readings_stale(None, now) and schedule.readings_stale(now - timedelta(hours=25), now)
    assert not schedule.readings_stale(now - timedelta(hours=23), now)


async def test_stale_readings_alert_once_and_say_when_they_are_back(env: Env, paths: Paths) -> None:
    bot, api, _, _ = make_bot(env, paths)
    pair(env)
    await bot.tick(api)
    assert api.sent == []  # the fixture's readings are fresh
    env.clock.advance(timedelta(hours=25))
    await bot.tick(api)
    await bot.tick(api)
    assert [t for _, t, _ in api.sent] == [msg.STALE_TEXT]
    from test_runner_service import add_readings

    add_readings(env.sm, env.clock)
    await bot.tick(api)
    assert api.sent[-1][1] == msg.FRESH_TEXT


async def test_daily_digest_at_the_chosen_time_once(env: Env, paths: Paths) -> None:
    bot, api, _, _ = make_bot(env, paths)
    pair(env)
    env.runtime.agents.append(hello_agent())
    await run_to_end(env)
    await bot.handle_update(api, message("/digest 7:30"))
    assert api.sent[-1][1] == "Daily digest at 07:30 (local time)."
    await bot.handle_update(api, message("/digest later"))
    assert "24-hour" in api.sent[-1][1]
    with env.sm() as s:
        assert pairing.digest_at(s) == "07:30"

    from test_runner_service import add_readings

    def digests() -> list[str]:
        return [t for _, t, _ in api.sent if t.startswith("☀️")]

    start = env.clock.now()
    env.clock.set(
        datetime.combine(start.date() + timedelta(days=1), datetime.min.time(), UTC) + timedelta(hours=7)
    )
    add_readings(env.sm, env.clock)
    await bot.tick(api)
    assert digests() == []  # 07:00: not yet
    env.clock.advance(timedelta(minutes=45))
    add_readings(env.sm, env.clock)
    await bot.tick(api)
    await bot.tick(api)
    [d] = digests()
    assert "Week: 5% used" in d and "Waiting for you: 1 to review" in d
    env.clock.advance(timedelta(days=1))
    add_readings(env.sm, env.clock)
    await bot.tick(api)
    assert len(digests()) == 2
    await bot.handle_update(api, message("/digest"))  # on demand
    assert len(digests()) == 3
    await bot.handle_update(api, message("/digest off"))
    with env.sm() as s:
        assert pairing.digest_at(s) is None


async def test_question_reminder_once_a_day_after_a_day(env: Env, paths: Paths) -> None:
    from test_runner_service import add_readings

    bot, api, _, _ = make_bot(env, paths)
    pair(env)
    env.runtime.agents.append(hello_agent())
    await run_to_end(env)

    def reminders() -> list[str]:
        return [t for _, t, _ in api.sent if t.startswith("⏳")]

    await bot.tick(api)
    assert reminders() == []
    for _ in range(2):
        env.clock.advance(timedelta(hours=25))
        add_readings(env.sm, env.clock)
        await bot.tick(api)
        await bot.tick(api)
    assert len(reminders()) == 2 and reminders()[0].startswith("⏳ Demo: 1 question waits for you")
    assert api.data(-1) == ["c:inbox"]


async def test_failed_run_alert(env: Env, paths: Paths) -> None:
    from surplus.db.models import RunRow

    bot, api, _, _ = make_bot(env, paths)
    pair(env)
    env.runtime.agents.append(hello_agent())
    run = await run_to_end(env)
    with env.sm.begin() as s:
        row = s.get(RunRow, run.id)
        assert row is not None
        row.state, row.error = "failed", "container exited 137"
    await bot.on_event(api, Event("run.changed", {"id": run.id, "project_id": "demo", "state": "running"}))
    assert api.sent == []
    await bot.on_event(api, Event("run.changed", {"id": run.id, "project_id": "demo", "state": "failed"}))
    assert api.sent[-1][1] == "❌ r1 · Demo · T-001 Say hello failed: container exited 137"


async def test_revise_reply_adds_a_task(env: Env, paths: Paths) -> None:
    from surplus.projects import backlog as bl

    bot, api, _, _ = make_bot(env, paths)
    pair(env)
    env.runtime.agents.append(hello_agent())
    run = await run_to_end(env)
    await bot.on_event(api, Event("run.reported", {"id": run.id, "project_id": "demo"}))
    report_message = 1000 + len(api.sent) - 1  # the report, then its question
    await bot.handle_update(api, message("looks fine", reply_to=report_message))
    assert "revise:" in api.sent[-1][1]
    await bot.handle_update(api, message("Revise:  also greet\nin Dutch", reply_to=report_message))
    assert api.sent[-1][1].startswith("Added T-003: Revise r1 (T-001): also greet in Dutch.")
    assert "merge r1 first" in api.sent[-1][1]
    text, _ = repo.ProjectFiles(env.folder).read(repo.DocName.BACKLOG)
    item = bl.parse(text).get("T-003")
    assert item.title == "Revise r1 (T-001): also greet in Dutch" and item.priority == 1
    assert "proposed" not in item.flags and "after r1: T-001 Say hello" in (item.acceptance or "")


# ------------------------------------------------------------------ the test message


class PingApi(FakeApi):
    """Records the token it was made with, fails on demand, and remembers being closed."""

    def __init__(self, error: TelegramError | None = None, hang: bool = False) -> None:
        super().__init__()
        self.error, self.hang = error, hang
        self.tokens: list[str] = []
        self.closed = 0

    def factory(self, token: str) -> PingApi:
        self.tokens.append(token)
        return self

    async def send_message(self, chat_id: int, text: str, buttons: list[list[Button]] | None = None) -> int:
        if self.hang:
            await asyncio.Event().wait()
        mid = await super().send_message(chat_id, text, buttons)
        if self.error:
            raise self.error
        return mid

    async def aclose(self) -> None:
        self.closed += 1


UNREACHABLE = TelegramError("sendMessage: ConnectError")
REFUSED = TelegramError("sendMessage: HTTP 401 Unauthorized", 401)
OWNER_CHAT = pairing.Paired(OWNER, OWNER, "me", datetime(2026, 12, 16, tzinfo=UTC))


async def test_send_test_sends_one_message_and_closes_the_client() -> None:
    api = PingApi()
    assert await ping.send_test(TOKEN, OWNER_CHAT, api.factory) == OWNER_CHAT
    assert api.sent == [(OWNER, msg.TEST_TEXT, None)]
    assert api.tokens == [TOKEN] and api.closed == 1


@pytest.mark.parametrize(
    ("token", "owner", "why"),
    [(None, OWNER_CHAT, "no bot token"), (None, None, "no bot token"), (TOKEN, None, "no chat is paired")],
)
async def test_send_test_without_setup_never_calls_telegram(
    token: str | None, owner: pairing.Paired | None, why: str
) -> None:
    api = PingApi()
    with pytest.raises(ping.NotSentError, match=why) as info:
        await ping.send_test(token, owner, api.factory)
    assert info.value.setup and api.tokens == [] and api.sent == []


@pytest.mark.parametrize(
    ("error", "why"), [(UNREACHABLE, "cannot be reached"), (REFUSED, "refused the message.*401")]
)
async def test_send_test_says_why_telegram_failed_and_does_not_retry(error: TelegramError, why: str) -> None:
    api = PingApi(error)
    with pytest.raises(ping.NotSentError, match=why) as info:
        await ping.send_test(TOKEN, OWNER_CHAT, api.factory)
    assert not info.value.setup and len(api.sent) == 1 and api.closed == 1


async def test_send_test_gives_up_when_telegram_hangs(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ping, "TEST_TIMEOUT", 0.01)
    api = PingApi(hang=True)
    with pytest.raises(ping.NotSentError, match="cannot be reached"):
        await ping.send_test(TOKEN, OWNER_CHAT, api.factory)
    assert api.closed == 1


async def test_http_errors_carry_the_status_only_when_telegram_answered() -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            403, json={"ok": False, "description": "Forbidden: bot was blocked by the user"}
        )

    def fail(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"cannot reach {request.url}")

    for handler, status in ((refuse, 403), (fail, None)):
        api = HttpTelegramApi(TOKEN, httpx.AsyncClient(transport=httpx.MockTransport(handler)))
        with pytest.raises(TelegramError) as info:
            await api.send_message(OWNER, "x")
        assert info.value.status == status and TOKEN not in str(info.value)


def test_api_test_message(paths: Paths) -> None:
    app = create_app(paths, Settings(), background=False)
    token = load_or_create_token(paths.api_token_file)
    bot: TelegramBot = app.state.telegram
    api = PingApi()
    bot.api_factory = api.factory
    with TestClient(app, base_url="http://127.0.0.1:8765") as c:
        assert c.post("/api/telegram/test").status_code == 401
        c.headers["Authorization"] = f"Bearer {token}"
        res = c.post("/api/telegram/test")
        assert res.status_code == 409 and "no bot token" in res.json()["detail"]
        write_secret(paths.secrets_file, "TELEGRAM_BOT_TOKEN", TOKEN)
        res = c.post("/api/telegram/test")
        assert res.status_code == 409 and "no chat is paired" in res.json()["detail"]
        with bot.sm.begin() as s:
            code = pairing.issue_code(s, bot.clock.now())
            assert pairing.redeem(s, bot.clock.now(), code.code, OWNER, OWNER, "me")
        assert api.sent == []
        res = c.post("/api/telegram/test")
        assert res.status_code == 200 and res.json() == {"sent_to": "me"}
        assert [chat for chat, _, _ in api.sent] == [OWNER]
        api.error = UNREACHABLE
        res = c.post("/api/telegram/test")
        assert res.status_code == 502 and "cannot be reached" in res.json()["detail"]


def test_cli_test_message(env: Env, paths: Paths, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SURPLUS_DATA_DIR", str(paths.data_dir))
    monkeypatch.setenv("SURPLUS_CONFIG_DIR", str(paths.config_dir))
    api = PingApi()
    monkeypatch.setattr("surplus.notify.telegram_api.HttpTelegramApi", api.factory)

    def run() -> tuple[int, str]:
        res = CliRunner().invoke(cli_app, ["telegram", "test"])
        assert TOKEN not in res.output
        return res.exit_code, res.output

    code, out = run()
    assert code == 1 and "Not sent: no bot token" in out
    write_secret(paths.secrets_file, "TELEGRAM_BOT_TOKEN", TOKEN)
    code, out = run()
    assert code == 1 and "Not sent: no chat is paired" in out
    assert api.sent == []
    pair(env)
    code, out = run()
    assert code == 0 and "Sent a test message to me." in out and len(api.sent) == 1
    api.error = UNREACHABLE
    code, out = run()
    assert code == 1 and "Not sent: Telegram cannot be reached" in out
