"""The Telegram bot (plan §10, Phase 6; ADR 0026): run reports, questions, alerts and commands on the phone.

- Long polling, so no public URL or open port. The token comes from `secrets.env` (`TELEGRAM_BOT_TOKEN`), is
  read again every poll, so adding it needs no restart; without it the bot sleeps.
- Only the paired chat (and the user who paired it) is answered. Everything else is ignored and logged, except
  that before pairing a private chat may send `/start` and `/pair CODE`.
- 👍/👎 under a run report rate the run at once, also after it was merged or discarded.
- Merge and discard ask first; the confirmation button works for 5 minutes (plan §10.3).
- When the agents are idle because the user has things to look at, it says so at most once per 6 hours.
- Once a minute it checks the opt-in daily digest, question reminders and stale readings (`schedule.py`).
- A reply "revise: …" to a run report adds a task to the backlog (the user's words, so not a proposal).
"""

from __future__ import annotations

import asyncio
import contextlib
from collections import OrderedDict
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta, tzinfo
from typing import Any

import structlog
from sqlalchemy.orm import Session, sessionmaker

from surplus import review
from surplus.clock import Clock
from surplus.collector.reset_watcher import project_reset
from surplus.collector.service import Collector
from surplus.db.models import RunRow
from surplus.dispatcher import Dispatcher
from surplus.domain.events import Event, EventBus
from surplus.inbox import Inbox, InboxError
from surplus.notify import messages as msg
from surplus.notify import pairing, ping, schedule, views
from surplus.notify.telegram_api import POLL_SECONDS, Button, HttpTelegramApi, TelegramApi, TelegramError
from surplus.optimizer import control
from surplus.planning import PlanService
from surplus.projects import backlog as bl
from surplus.projects import repo
from surplus.projects.service import ProjectService
from surplus.runner.report import RunReport
from surplus.runner.service import RunActionError, RunNotFoundError, RunService
from surplus.runner.state import Rating, RunState, as_rating

log = structlog.get_logger(__name__)

TOKEN_RECHECK = 60.0  # seconds between looks at secrets.env while there is no token
TIMER_SECONDS = 60.0
IDLE_EVERY = timedelta(hours=6)
MAX_LISTED = 10
MESSAGE_MEMORY = 200  # question and report messages remembered for text replies
PAUSE_DEFAULT = "3h"


def _obj(value: object) -> dict[str, Any]:
    """Telegram's JSON, untyped: a dict or nothing."""
    return value if isinstance(value, dict) else {}


def _aware(when: datetime) -> datetime:
    """SQLite gives naive datetimes back; they are UTC."""
    return when if when.tzinfo else when.replace(tzinfo=UTC)


class TelegramBot:
    def __init__(
        self,
        sm: sessionmaker[Session],
        clock: Clock,
        bus: EventBus,
        token: Callable[[], str | None],
        runs: RunService,
        inbox: Inbox,
        projects: ProjectService,
        dispatcher: Dispatcher,
        collector: Collector,
        api_factory: Callable[[str], TelegramApi] = HttpTelegramApi,
        planner: PlanService | None = None,
        tz: tzinfo = UTC,
    ) -> None:
        self.sm, self.clock, self.bus = sm, clock, bus
        self.token = token
        self.runs, self.inbox, self.projects = runs, inbox, projects
        self.dispatcher, self.collector = dispatcher, collector
        self.api_factory = api_factory
        self.planner, self.tz = planner, tz
        self.connected = False
        self._offset: int | None = None
        # Messages sent, for text replies: question message → (project, run, Qn); run report message → run.
        self._questions: OrderedDict[int, tuple[str, int, str]] = OrderedDict()
        self._reports: OrderedDict[int, int] = OrderedDict()
        self._last_idle: datetime | None = None
        self._stale_alerted = False

    # ------------------------------------------------------------------ loops

    async def run_forever(self) -> None:
        while True:
            token = await asyncio.to_thread(self.token)
            if not token:
                await asyncio.sleep(TOKEN_RECHECK)
                continue
            api = self.api_factory(token)
            log.info("telegram.started")
            events = asyncio.create_task(self._events(api))
            timer = asyncio.create_task(self._timer(api))
            try:
                await self._poll(api, token)
                log.info("telegram.token_changed")
            except Exception:  # a bug must not end the bot for good: log it, start over after a pause
                log.exception("telegram.loop_failed")
                await asyncio.sleep(TOKEN_RECHECK)
            finally:
                self.connected = False
                for task in (events, timer):
                    task.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await task
                close = getattr(api, "aclose", None)
                if close is not None:
                    await close()

    async def _poll(self, api: TelegramApi, token: str) -> None:
        backoff = 5.0
        while True:
            if await asyncio.to_thread(self.token) != token:
                return
            try:
                updates = await api.get_updates(self._offset, POLL_SECONDS)
            except TelegramError as exc:
                self.connected = False
                log.warning("telegram.poll_failed", error=str(exc), retry_s=backoff)
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 300.0)
                continue
            self.connected, backoff = True, 5.0
            for update in updates:
                self._offset = int(update.get("update_id", 0)) + 1
                await self.handle_update(api, update)

    async def _timer(self, api: TelegramApi) -> None:
        while True:
            await asyncio.sleep(TIMER_SECONDS)
            await self.tick(api)

    async def _events(self, api: TelegramApi) -> None:
        async with self.bus.subscribe() as q:
            while True:
                event = await q.get()
                await self.on_event(api, event)

    # ------------------------------------------------------------------ helpers

    def _owner(self) -> pairing.Paired | None:
        with self.sm() as session:
            return pairing.paired(session)

    async def send_test(self) -> pairing.Paired:
        """One test message to the paired chat; `ping.NotSentError` says why not."""
        token = await asyncio.to_thread(self.token)
        owner = await asyncio.to_thread(self._owner)
        return await ping.send_test(token, owner, self.api_factory)

    async def _send(
        self, api: TelegramApi, chat_id: int, text: str, buttons: list[list[Button]] | None = None
    ) -> int:
        return await api.send_message(chat_id, text, buttons)

    @staticmethod
    def _remember[V](memory: OrderedDict[int, V], message_id: int, value: V) -> None:
        memory[message_id] = value
        while len(memory) > MESSAGE_MEMORY:
            memory.popitem(last=False)

    def _waiting_runs(self) -> list[RunRow]:
        return [r for r in self.runs.list_runs(limit=200) if r.state == RunState.AWAITING_FEEDBACK.value]

    def _project_name(self, project_id: str) -> str:
        return views.project_name(self.projects, project_id)

    def _run_view(self, row: RunRow) -> tuple[msg.RunView, RunReport | None]:
        return views.run_view(self.projects, row)

    @staticmethod
    def _run_buttons(row: RunRow) -> list[list[Button]]:
        waiting = row.state == RunState.AWAITING_FEEDBACK.value
        return msg.run_buttons(row.id, bool(row.head_sha and row.branch), as_rating(row.rating), waiting)

    async def _send_run(self, api: TelegramApi, chat_id: int, row: RunRow, with_questions: bool) -> None:
        view, report = await asyncio.to_thread(self._run_view, row)
        mid = await self._send(api, chat_id, msg.run_text(view), self._run_buttons(row))
        self._remember(self._reports, mid, row.id)
        if with_questions and report and report.questions:
            pending = {(q.run_id, q.question_id) for q in await asyncio.to_thread(self.inbox.pending)}
            for q in report.questions:
                if (row.id, q.id) not in pending:
                    continue
                text = msg.question_text(view.project_name, row.id, q.id, q.text, q.recommended)
                mid = await self._send(
                    api, chat_id, text, msg.question_buttons(row.id, q.id, tuple(q.options))
                )
                self._remember(self._questions, mid, (row.project_id, row.id, q.id))

    # ------------------------------------------------------------------ outbound (events)

    async def on_event(self, api: TelegramApi, event: Event) -> None:
        try:
            owner = await asyncio.to_thread(self._owner)
            if owner is None:
                return
            if event.type == "run.reported":
                row = await asyncio.to_thread(self.runs.get, int(event.data["id"]))
                await self._send_run(api, owner.chat_id, row, with_questions=True)
            elif event.type == "project.paused":
                name = await asyncio.to_thread(self._project_name, str(event.data.get("project_id", "")))
                reason = str(event.data.get("reason", "circuit breaker"))
                await self._send(api, owner.chat_id, msg.paused_text(name, reason))
            elif event.type == "dispatcher.idle":
                await self._on_idle(api, owner.chat_id, event.data)
            elif event.type == "run.changed" and event.data.get("state") == RunState.FAILED.value:
                row = await asyncio.to_thread(self.runs.get, int(event.data["id"]))
                name = await asyncio.to_thread(self._project_name, row.project_id)
                task = " ".join(x for x in (row.task_id, row.task_title) if x)
                await self._send(api, owner.chat_id, msg.failed_text(row.id, name, task, row.error))
        except TelegramError as exc:
            log.warning("telegram.send_failed", event=event.type, error=str(exc))
        except Exception:
            log.exception("telegram.event_failed", event=event.type)

    async def _on_idle(self, api: TelegramApi, chat_id: int, data: dict[str, Any]) -> None:
        if not data.get("user_can_unblock"):
            return
        now = self.clock.now()
        if self._last_idle is not None and now - self._last_idle < IDLE_EVERY:
            return
        self._last_idle = now
        review, proposed, answer = int(data["review"]), int(data["proposed"]), int(data["answer"])
        await self._send(
            api,
            chat_id,
            msg.idle_text(float(data["allowed_now"]), review, proposed, answer),
            msg.idle_buttons(review, proposed, answer),
        )
        log.info("telegram.idle_sent", review=review, proposed=proposed, answer=answer)

    # ------------------------------------------------------------------ outbound (the clock)

    async def tick(self, api: TelegramApi) -> None:
        """Once a minute: stale readings, question reminders, the daily digest."""
        try:
            owner = await asyncio.to_thread(self._owner)
            if owner is None:
                return
            await self._check_stale(api, owner.chat_id)
            await self._check_reminders(api, owner.chat_id)
            await self._check_digest(api, owner.chat_id)
        except TelegramError as exc:
            log.warning("telegram.send_failed", event="tick", error=str(exc))
        except Exception:
            log.exception("telegram.tick_failed")

    def _state(self) -> dict[str, object]:
        with self.sm() as session:
            return pairing.sent_state(session)

    def _save_state(self, state: dict[str, object]) -> None:
        with self.sm.begin() as session:
            pairing.save_sent_state(session, state)

    async def _check_stale(self, api: TelegramApi, chat_id: int) -> None:
        latest = await asyncio.to_thread(self.collector.latest)
        newest = max((_aware(r.ts) for r in latest), default=None)
        stale = schedule.readings_stale(newest, self.clock.now())
        if stale and not self._stale_alerted:
            self._stale_alerted = True
            await self._send(api, chat_id, msg.STALE_TEXT)
            log.info("telegram.stale_sent", newest=newest.isoformat() if newest else None)
        elif not stale and self._stale_alerted:
            self._stale_alerted = False
            await self._send(api, chat_id, msg.FRESH_TEXT)

    async def _check_reminders(self, api: TelegramApi, chat_id: int) -> None:
        now = self.clock.now()
        pending = await asyncio.to_thread(self.inbox.pending)
        if not pending:
            return
        state = await asyncio.to_thread(self._state)
        raw = state.get("reminded")
        reminded: dict[str, datetime] = {}
        for project, iso in (raw if isinstance(raw, dict) else {}).items():
            with contextlib.suppress(ValueError, TypeError):
                reminded[str(project)] = datetime.fromisoformat(str(iso))
        due = schedule.reminders_due(((q.project_id, _aware(q.asked_at)) for q in pending), reminded, now)
        if not due:
            return
        names = {q.project_id: q.project_name for q in pending}
        for r in due:
            await self._send(
                api,
                chat_id,
                msg.reminder_text(names.get(r.project_id, r.project_id), r.count, r.oldest, now),
                msg.idle_buttons(0, 0, r.count),
            )
            reminded[r.project_id] = now
        await asyncio.to_thread(
            self._save_state, {**state, "reminded": {p: t.isoformat() for p, t in reminded.items()}}
        )
        log.info("telegram.reminders_sent", projects=[r.project_id for r in due])

    async def _check_digest(self, api: TelegramApi, chat_id: int) -> None:
        def read() -> tuple[str | None, dict[str, object]]:
            with self.sm() as session:
                return pairing.digest_at(session), pairing.sent_state(session)

        at_text, state = await asyncio.to_thread(read)
        try:
            at = schedule.parse_time(at_text) if at_text else None
        except ValueError:
            return
        last: date | None = None
        with contextlib.suppress(ValueError, TypeError):
            last = date.fromisoformat(str(state.get("digest_sent")))
        now_local = self.clock.now().astimezone(self.tz)
        if not schedule.digest_due(now_local, at, last):
            return
        await self._send_digest(api, chat_id)
        await asyncio.to_thread(self._save_state, {**state, "digest_sent": now_local.date().isoformat()})

    def _digest(self) -> msg.DigestView:
        now = self.clock.now()
        since = now - timedelta(hours=24)
        recent = [r for r in self.runs.list_runs(limit=200) if r.ended_at and _aware(r.ended_at) >= since]
        week = next((r for r in self.collector.latest() if r.bucket == "seven_day"), None)
        room: float | None = None
        if self.planner is not None:
            try:
                live = self.planner.current()
                room = live.plan.weekly.surplus if live.plan else None
            except Exception:  # the digest goes out without the plan rather than not at all
                log.exception("telegram.digest_plan_failed")
        return msg.DigestView(
            day=now.astimezone(self.tz),
            finished=len(recent),
            merged=sum(r.resolution == "merged" for r in recent),
            waiting=sum(r.state == RunState.AWAITING_FEEDBACK.value for r in recent),
            failed=sum(r.state == RunState.FAILED.value for r in recent),
            good=sum(r.rating == "good" for r in recent),
            bad=sum(r.rating == "bad" for r in recent),
            spent_pct=sum(r.spent_pct_est or 0.0 for r in recent),
            week_used=week.used_pct if week else None,
            week_reset=None
            if week is None or week.resets_at is None
            else project_reset(week.resets_at, week.bucket, now),
            agent_room=room,
            review=len(self._waiting_runs()),
            questions=len(self.inbox.pending()),
            proposed=len(self.projects.proposed()),
        )

    async def _send_digest(self, api: TelegramApi, chat_id: int) -> None:
        d = await asyncio.to_thread(self._digest)
        buttons = msg.idle_buttons(d.review, d.proposed, d.questions)
        await self._send(api, chat_id, msg.digest_text(d, self.clock.now()), buttons)
        log.info("telegram.digest_sent")

    # ------------------------------------------------------------------ inbound

    async def handle_update(self, api: TelegramApi, update: dict[str, Any]) -> None:
        try:
            if isinstance(cb := update.get("callback_query"), dict):
                await self._on_callback(api, cb)
            elif isinstance(message := update.get("message"), dict):
                await self._on_message(api, message)
        except TelegramError as exc:
            log.warning("telegram.reply_failed", error=str(exc))
        except Exception:
            log.exception("telegram.update_failed")

    async def _on_message(self, api: TelegramApi, message: dict[str, Any]) -> None:
        chat = _obj(message.get("chat"))
        sender = _obj(message.get("from"))
        chat_id, user_id = chat.get("id"), sender.get("id")
        if not isinstance(chat_id, int) or not isinstance(user_id, int):
            return
        text = str(message.get("text") or "")
        command = msg.parse_command(text)
        owner = await asyncio.to_thread(self._owner)
        if owner is None:
            await self._unpaired(api, chat, sender, chat_id, user_id, command)
            return
        if chat_id != owner.chat_id or user_id != owner.user_id:
            log.warning("telegram.unauthorised", chat_id=chat_id, user_id=user_id, kind="message")
            return
        if command is None:
            replied = _obj(message.get("reply_to_message")).get("message_id", 0)
            ref = self._questions.get(replied)
            if ref is not None:
                await self._answer(api, chat_id, ref[1], ref[2], text)
            elif replied in self._reports:
                await self._revise(api, chat_id, self._reports[replied], text)
            else:
                await self._send(
                    api, chat_id, "Send /help for what I can do. To answer a question, reply to it."
                )
            return
        await self._command(api, owner, command[0], command[1])

    async def _unpaired(
        self,
        api: TelegramApi,
        chat: dict[str, Any],
        sender: dict[str, Any],
        chat_id: int,
        user_id: int,
        command: tuple[str, str] | None,
    ) -> None:
        if chat.get("type") != "private" or command is None or command[0] not in ("start", "pair"):
            log.warning("telegram.unauthorised", chat_id=chat_id, user_id=user_id, kind="unpaired")
            return
        if command[0] == "start" or not command[1]:
            await self._send(
                api,
                chat_id,
                "This is a Surplus bot. Get a pairing code in the Surplus dashboard (Phone) or with "
                "`surplus telegram pair`, then send /pair CODE.",
            )
            return
        name = str(sender.get("username") or sender.get("first_name") or "")

        def redeem() -> bool:
            with self.sm.begin() as session:
                return pairing.redeem(session, self.clock.now(), command[1], chat_id, user_id, name)

        if await asyncio.to_thread(redeem):
            log.info("telegram.paired", chat_id=chat_id, user_id=user_id)
            await self._send(
                api, chat_id, "Paired. This chat now gets Surplus run reports and questions.\n\n" + msg.HELP
            )
        else:
            log.warning("telegram.pair_refused", chat_id=chat_id, user_id=user_id)
            await self._send(api, chat_id, "That code is wrong or expired. Get a new one and try again.")

    async def _command(self, api: TelegramApi, owner: pairing.Paired, name: str, arg: str) -> None:
        chat_id = owner.chat_id
        if name in ("start", "help"):
            await self._send(api, chat_id, msg.HELP)
        elif name == "pair":
            await self._send(api, chat_id, "This chat is already paired.")
        elif name == "status":
            await self._send(api, chat_id, await asyncio.to_thread(self._status))
        elif name == "review":
            rows = await asyncio.to_thread(self._waiting_runs)
            if not rows:
                await self._send(api, chat_id, "No run waits for your review.")
            for row in rows[:MAX_LISTED]:
                await self._send_run(api, chat_id, row, with_questions=False)
            if len(rows) > MAX_LISTED:
                await self._send(api, chat_id, f"… and {len(rows) - MAX_LISTED} more in the dashboard.")
        elif name == "proposals":
            await self._proposals(api, chat_id)
        elif name == "inbox":
            await self._inbox(api, chat_id)
        elif name == "pause":
            await self._pause(api, chat_id, arg or PAUSE_DEFAULT)
        elif name == "resume":
            had = await self.dispatcher.resume()
            await self._send(api, chat_id, "Resumed." if had else "Surplus was not paused.")
        elif name == "digest":
            await self._digest_command(api, chat_id, arg)
        elif name == "unpair":

            def unpair() -> bool:
                with self.sm.begin() as session:
                    return pairing.unpair(session)

            await asyncio.to_thread(unpair)
            log.info("telegram.unpaired", chat_id=chat_id)
            await self._send(api, chat_id, "Unpaired. This chat no longer controls Surplus.")
        else:
            await self._send(api, chat_id, f"Unknown command /{name}.\n\n{msg.HELP}")

    async def _digest_command(self, api: TelegramApi, chat_id: int, arg: str) -> None:
        if not arg:
            await self._send_digest(api, chat_id)
            return
        at: str | None = None
        if arg.lower() != "off":
            try:
                at = schedule.parse_time(arg).strftime("%H:%M")
            except ValueError as exc:
                await self._send(api, chat_id, f"{exc}, or /digest off.")
                return

        def save() -> None:
            with self.sm.begin() as session:
                pairing.set_digest_at(session, at)

        await asyncio.to_thread(save)
        log.info("telegram.digest_set", at=at)
        await self._send(api, chat_id, f"Daily digest at {at} (local time)." if at else "Daily digest off.")

    def _status(self) -> str:
        now = self.clock.now()
        latest = sorted(self.collector.latest(), key=lambda r: (r.bucket != "five_hour", r.bucket))
        st = self.dispatcher.status
        view = msg.StatusView(
            buckets=tuple(
                (
                    r.bucket,
                    r.used_pct,
                    None if r.resets_at is None else project_reset(r.resets_at, r.bucket, now),
                )
                for r in latest
            ),
            decision=st.decision.reason if st.decision else None,
            paused=st.pause.describe() if st.pause else None,
            auto=st.auto_enabled,
            active_runs=tuple(f"r{r.id} {r.task_id or ''}".strip() for r in self.runs.active_runs()),
            review=len(self._waiting_runs()),
            questions=len(self.inbox.pending()),
            proposed=len(self.projects.proposed()),
        )
        return msg.status_text(view, now)

    async def _proposals(self, api: TelegramApi, chat_id: int) -> None:
        tasks = await asyncio.to_thread(self.projects.proposed)
        if not tasks:
            await self._send(api, chat_id, "No proposed tasks.")
            return
        for t in tasks[:MAX_LISTED]:
            size = f" ({t.size})" if t.size else ""
            await self._send(
                api,
                chat_id,
                f"{t.project_name} · {t.task_id}{size}\n{t.title}",
                msg.accept_buttons(t.project_id, t.task_id),
            )
        if len(tasks) > MAX_LISTED:
            await self._send(api, chat_id, f"… and {len(tasks) - MAX_LISTED} more in the dashboard.")

    async def _inbox(self, api: TelegramApi, chat_id: int) -> None:
        pending = await asyncio.to_thread(self.inbox.pending)
        if not pending:
            await self._send(api, chat_id, "No questions wait for you.")
            return
        for q in pending[:MAX_LISTED]:
            text = msg.question_text(q.project_name, q.run_id, q.question_id, q.text, q.recommended)
            mid = await self._send(
                api, chat_id, text, msg.question_buttons(q.run_id, q.question_id, q.options)
            )
            self._remember(self._questions, mid, (q.project_id, q.run_id, q.question_id))

    async def _pause(self, api: TelegramApi, chat_id: int, arg: str) -> None:
        try:
            span = None if arg == "until-resume" else control.parse_duration(arg)
        except ValueError as exc:
            await self._send(api, chat_id, f"{exc}. Try /pause 3h.")
            return
        state = await self.dispatcher.pause(span, "from Telegram")
        await self._send(api, chat_id, f"Surplus is {state.describe()}. /resume ends it early.")

    async def _answer(
        self, api: TelegramApi, chat_id: int, run_id: int, question_id: str, text: str | None
    ) -> str:
        pending = await asyncio.to_thread(self.inbox.pending)
        q = next((p for p in pending if p.run_id == run_id and p.question_id == question_id), None)
        if q is None:
            await self._send(api, chat_id, f"r{run_id} {question_id} has already been answered.")
            return "already answered"
        try:
            await asyncio.to_thread(self.inbox.answer, q.project_id, run_id, question_id, text)
        except InboxError as exc:
            await self._send(api, chat_id, f"Not saved: {exc}")
            return "not saved"
        said = text if text is not None else "skipped (the agent decides)"
        task = f" The next run of {q.task_id} sees it." if q.task_id else ""
        await self._send(api, chat_id, f"Saved r{run_id} {question_id}: {said}.{task}")
        return "saved"

    async def _revise(self, api: TelegramApi, chat_id: int, run_id: int, text: str) -> None:
        """`revise: …` in reply to a run report → a new task in that project (plan §10.3)."""
        wanted = msg.parse_revise(text)
        if wanted is None:
            await self._send(
                api, chat_id, 'To ask for changes, reply to the report with "revise: what to change".'
            )
            return
        try:
            row = await asyncio.to_thread(self.runs.get, run_id)
        except RunNotFoundError:
            await self._send(api, chat_id, f"r{run_id} no longer exists.")
            return
        added: list[bl.BacklogItem] = []

        def add(doc: bl.Backlog) -> None:
            added.append(review.add_request(doc, wanted, row))

        try:
            await asyncio.to_thread(self.projects.edit_backlog_latest, row.project_id, add)
        except (repo.ConflictError, ValueError, KeyError) as exc:
            await self._send(api, chat_id, f"Not added: {exc}")
            return
        log.info("telegram.revise_added", run=run_id, project=row.project_id, task=added[-1].id)
        note = (
            ""
            if row.resolution == "merged"
            else f" It starts from the base branch, so merge r{run_id} first if the change builds on it."
        )
        await self._send(api, chat_id, f"Added {added[-1].id}: {added[-1].title}.{note}")

    # ------------------------------------------------------------------ buttons

    async def _on_callback(self, api: TelegramApi, cb: dict[str, Any]) -> None:
        sender = _obj(cb.get("from"))
        message = _obj(cb.get("message"))
        chat = _obj(message.get("chat"))
        owner = await asyncio.to_thread(self._owner)
        if owner is None or sender.get("id") != owner.user_id or chat.get("id") != owner.chat_id:
            log.warning(
                "telegram.unauthorised", chat_id=chat.get("id"), user_id=sender.get("id"), kind="button"
            )
            return
        callback_id = str(cb.get("id", ""))
        message_id = message.get("message_id")
        parsed = msg.parse_callback(str(cb.get("data", "")))
        if parsed is None:
            await api.answer_callback(callback_id, "This button no longer works.")
            return
        report = message_id if isinstance(message_id, int) else None
        if parsed.kind == "rate" and parsed.run_id is not None and parsed.rating is not None:
            await self._rate(api, owner.chat_id, report, callback_id, parsed.run_id, parsed.rating)
            return
        toast, done = await self._act(api, owner, parsed)
        await api.answer_callback(callback_id, toast)
        if done and report is not None:
            left: list[list[Button]] = []
            if parsed.kind in ("merge_ask", "discard_ask") and parsed.run_id is not None:
                # Under a report whose run was already decided: only rating it is left.
                with contextlib.suppress(RunNotFoundError):
                    left = self._run_buttons(await asyncio.to_thread(self.runs.get, parsed.run_id))
            await api.set_buttons(owner.chat_id, report, left)

    async def _rate(
        self,
        api: TelegramApi,
        chat_id: int,
        message_id: int | None,
        callback_id: str,
        run_id: int,
        rating: Rating,
    ) -> None:
        try:
            before = as_rating((await asyncio.to_thread(self.runs.get, run_id)).rating)
            # Not in a thread: it publishes an event, and the bus belongs to this loop.
            row = self.runs.rate(run_id, rating)
        except RunNotFoundError:
            await api.answer_callback(callback_id, "That run no longer exists.")
            return
        except RunActionError as exc:
            await api.answer_callback(callback_id, f"Not rated: {exc}.")
            return
        await api.answer_callback(callback_id, f"Rated r{run_id} {msg.RATINGS[rating]}.")
        # Telegram refuses an edit that changes nothing.
        if message_id is not None and before != rating:
            await api.set_buttons(chat_id, message_id, self._run_buttons(row))

    async def _act(self, api: TelegramApi, owner: pairing.Paired, cb: msg.Callback) -> tuple[str, bool]:
        """(a short toast, whether the pressed message's buttons are used up)."""
        chat_id = owner.chat_id
        if cb.kind == "command" and cb.command:
            await self._command(api, owner, cb.command, "")
            return "", False
        if cb.kind == "accept" and cb.project and cb.task:
            return await self._accept(api, chat_id, cb.project, cb.task)
        if cb.kind == "answer" and cb.run_id is not None and cb.question:
            text: str | None = None
            if cb.option is not None:
                pending = await asyncio.to_thread(self.inbox.pending)
                q = next((p for p in pending if p.run_id == cb.run_id and p.question_id == cb.question), None)
                if q is None or cb.option >= len(q.options):
                    return "Already answered.", True
                text = q.options[cb.option]
            return await self._answer(api, chat_id, cb.run_id, cb.question, text), True
        if cb.run_id is None:
            return "This button no longer works.", True
        try:
            row = await asyncio.to_thread(self.runs.get, cb.run_id)
        except RunNotFoundError:
            return "That run no longer exists.", True
        if row.state != RunState.AWAITING_FEEDBACK.value:
            return f"r{row.id} was already {row.resolution or row.state.replace('_', ' ')}.", True
        title = " ".join(x for x in (row.task_id, row.task_title) if x)
        if cb.kind in ("merge_ask", "discard_ask"):
            kind = "merge" if cb.kind == "merge_ask" else "discard"
            question = (
                f"Merge r{row.id} ({title}) into {row.base_branch or 'its base branch'} of "
                f"{self._project_name(row.project_id)}? This changes the project's code."
                if kind == "merge"
                else f"Discard r{row.id} ({title})? Its branch and work are deleted."
            )
            await self._send(api, chat_id, question, msg.confirm_buttons(kind, row.id, self.clock.now()))
            return "Confirm below.", False
        if not msg.confirm_valid(cb, self.clock.now()):
            return "That confirmation expired. Press Merge or Discard again.", True
        try:
            if cb.kind == "merge":
                merged = await self.runs.merge_or_fix(row.id)
                if merged.state != RunState.DONE.value:
                    text = (
                        f"r{row.id} ({title}) conflicts with newer work. Claude combines them, then merges."
                    )
                    await self._send(api, chat_id, text)
                    return "Claude is on it.", True
                log.info("telegram.merged", run=row.id)
                await self._send(api, chat_id, f"Merged r{row.id} ({title}).")
                return "Merged.", True
            if cb.kind == "discard":
                await self.runs.discard(row.id)
                log.info("telegram.discarded", run=row.id)
                await self._send(api, chat_id, f"Discarded r{row.id} ({title}).")
                return "Discarded.", True
        except RunActionError as exc:
            await self._send(api, chat_id, f"r{row.id} not changed: {exc}")
            return "Not changed.", True
        return "This button no longer works.", True

    async def _accept(
        self, api: TelegramApi, chat_id: int, project_id: str, task_id: str
    ) -> tuple[str, bool]:
        def edit(doc: bl.Backlog) -> None:
            if not review.accept(doc, task_id):
                raise ValueError(f"{task_id} is not a proposal any more")

        try:
            await asyncio.to_thread(self.projects.edit_backlog_latest, project_id, edit)
        except Exception as exc:  # not found, not a proposal, an unreadable backlog: say it, change nothing
            await self._send(api, chat_id, f"{task_id} not accepted: {exc}")
            return "Not accepted.", True
        log.info("telegram.accepted", project=project_id, task=task_id)
        return f"Accepted {task_id}: agents may work on it now.", True
