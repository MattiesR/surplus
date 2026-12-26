"""The dispatcher tick (plan §7.3): the thin shell around `optimizer.guard_rails`.

It runs right after every log ingestion (so the kill switch holds back new runs within one tick, 60 s by
default, of the user's activity; running agents keep to their hard stops, ADR 0038) and after a pause or
resume from the API. When the user has turned automatic runs on
(ADR 0017) and the guard rails allow a start, it selects a task (ADR 0016) and starts it with the plan's
`allowed_now` as its hard stop and its share of it as the room for the task. Up to the user's number of
parallel runs work at once; while automatic runs are active the plan is recomputed every tick, so they stop
when it has no room left (ADR 0024).
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta

import structlog
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from surplus import preferences
from surplus.clock import Clock
from surplus.collector.service import Collector
from surplus.db.models import RunRow, SettingRow
from surplus.domain.events import Event, EventBus
from surplus.inbox import Inbox
from surplus.optimizer import control
from surplus.optimizer.guard_rails import (
    BREAKER_FAILURES,
    ActiveRun,
    FinishedRun,
    GuardDecision,
    breaker_trips,
    guard,
    kept_going,
)
from surplus.optimizer.quiet import Holiday, ModeState, check_modes
from surplus.optimizer.selection import Candidate, Idle, Selection, idle, select_task
from surplus.planning import PlanService
from surplus.predictor.activity import Activity
from surplus.predictor.template import WorkingHours
from surplus.projects import repo
from surplus.projects.service import ProjectService
from surplus.runner.service import PreflightError, RunActionError, RunService, run_name
from surplus.runner.state import RunState

log = structlog.get_logger(__name__)
BREAKER_KEY = "breaker:{}"
AUTO_BACKOFF = timedelta(minutes=30)  # a task whose automatic start was refused is not retried before this
FINISHED = frozenset({RunState.AWAITING_FEEDBACK, RunState.DONE, RunState.FAILED})


@dataclass(frozen=True)
class Waiting:
    """Automatic runs found nothing to start that only the user can change (T-043): open tasks held back by a
    run waiting for review (their own, or of a task they depend on) or by a question, and proposed tasks not
    accepted yet. For a dashboard banner."""

    review: int
    answer: int
    proposed: int
    review_runs: tuple[int, ...] = ()  # runs awaiting review that hold a task back, oldest first
    proposed_projects: tuple[str, ...] = ()  # projects with proposed tasks, in registry order


@dataclass
class DispatcherStatus:
    at: datetime | None = None
    activity: Activity | None = None
    pause: control.PauseState | None = None
    decision: GuardDecision | None = None
    tripped: list[str] = field(default_factory=list)  # projects paused by the breaker in this process
    auto_enabled: bool = False
    run_while_active: bool = False
    parallel_runs: int = 1
    quiet_hours: WorkingHours | None = None
    holiday: Holiday | None = None  # current or upcoming
    modes: ModeState | None = None
    waiting: Waiting | None = None  # set only while automatic runs are idle because they wait on the user


class Dispatcher:
    def __init__(
        self,
        sm: sessionmaker[Session],
        clock: Clock,
        bus: EventBus,
        collector: Collector,
        runs: RunService,
        projects: ProjectService,
        max_concurrent: int,
        planner: PlanService | None = None,
        inbox: Inbox | None = None,
    ) -> None:
        self.sm, self.clock, self.bus = sm, clock, bus
        self.planner = planner
        self.inbox = inbox
        self._backoff: dict[tuple[str, str], datetime] = {}
        self.collector, self.runs, self.projects = collector, runs, projects
        self.max_concurrent = max_concurrent
        self.status = DispatcherStatus()
        self._last_reason: str | None = None
        self._waiting: Waiting | None = None

    async def tick(self, allow_start: bool = False) -> GuardDecision:
        """Apply the guard rails. Only the regular loop passes `allow_start` (via `loop_tick`): a page load
        or a pause/resume never starts a run."""
        now = self.clock.now()
        activity = self.collector.activity()
        with self.sm() as session:
            pause = control.get_pause(session, now)
            enabled = preferences.auto_runs_enabled(session)
            while_active = preferences.run_while_active(session)
            parallel = preferences.parallel_runs(session, self.max_concurrent)
            quiet = preferences.get_quiet_hours(session)
            holiday = preferences.get_holiday(session, now)
        modes = check_modes(now, self.collector.settings.tz(), quiet, holiday)
        active = [
            ActiveRun(r.id, r.trigger, r.started_at if r.state == RunState.RUNNING.value else None)
            for r in self.runs.active_runs()
        ]
        fresh = self.runs.resets_fresh()
        new_code = await asyncio.to_thread(self.runs.new_code) if enabled else None
        allowed: float | None = None
        week_cap: float | None = None
        # Quiet hours or a holiday block automatic runs like a pause does (ADR 0030); the guard stops them.
        may_work = pause is None and modes.blocked is None
        held = activity.active and not while_active  # the kill switch: no starts, running agents go on
        start_possible = (
            enabled and may_work and not held and new_code is None and len(active) < parallel and fresh
        )
        # Stale reset times could show an old window as full: no plan-room stops on them.
        watch = may_work and fresh and any(r.trigger == "auto" for r in active)
        if (start_possible or watch) and self.planner:
            # Plan only when a run could start or automatic runs are working: the plan reads weeks of history.
            live = await asyncio.to_thread(self.planner.current, held)
            allowed = live.plan.allowed_now if live.plan else None
            if live.plan:
                # The run's weekly hard stop: the plan's room this week, never past the weekly cap (ADR 0021),
                # so a run that costs more than the conversion assumed cannot eat the user's forecast.
                wk = live.plan.weekly
                week_cap = min(wk.cap, 100.0 - wk.free + wk.surplus)
        decision = guard(
            activity,
            pause.describe() if pause else None,
            active,
            allowed_now=allowed,
            resets_fresh=fresh,
            max_concurrent=parallel,
            auto_enabled=enabled,
            while_active=while_active,
            modes_block=modes.blocked,
            new_code=new_code,
        )
        for stop in decision.stops:
            try:
                await self.runs.stop(stop.run_id, stop.reason, stop.detail)
                log.info("dispatcher.stop", run=stop.run_id, reason=stop.reason.value, detail=stop.detail)
            except RunActionError:
                pass  # it ended or is already wrapping up
        if activity.last_seen is not None:
            for run_id in kept_going(activity, active, decision.stops):
                self.runs.mark_kept_going(run_id, activity.last_seen)
        self._check_breakers()
        if self.status.tripped:  # a project the user set active again needs nothing from them
            paused = {
                r.id
                for r in self.projects.registry.rows(include_missing=False)
                if r.status == repo.ProjectStatus.PAUSED.value
            }
            self.status.tripped = [p for p in self.status.tripped if p in paused]
        started: RunRow | None = None
        if not decision.auto_start or allowed is None:
            self._waiting = None  # nothing could start anyway: the agents do not wait on the user
        elif allow_start:
            started, why = await self._start_auto(allowed, week_cap, decision.room)
            decision = GuardDecision(decision.stops, decision.auto_start, f"{decision.reason}; {why}")
        elif self._waiting is not None:
            # A page load never starts a run, but what the user just dealt with leaves the banner at once.
            self._select(decision.room if decision.room is not None else allowed)
        changed = decision.reason != self._last_reason or bool(decision.stops) or started is not None
        self.status = DispatcherStatus(
            now,
            activity,
            pause,
            decision,
            self.status.tripped,
            enabled,
            while_active,
            parallel,
            quiet,
            holiday,
            modes,
            self._waiting,
        )
        if changed:
            self._last_reason = decision.reason
            log.info(
                "dispatcher.decision",
                reason=decision.reason,
                auto_enabled=enabled,
                run_while_active=while_active,
                parallel_runs=parallel,
                auto_start=decision.auto_start,
                allowed_now=allowed,
                user_active=activity.active,
                activity=activity.reason,
                paused=pause is not None,
                quiet_now=modes.quiet_now,
                holiday_now=modes.holiday_now,
                modes_block=modes.blocked,
                active_runs=[r.id for r in active],
                stops=[s.run_id for s in decision.stops],
                started=started.id if started else None,
            )
            self.bus.publish(Event("dispatcher.updated", {"reason": decision.reason}))
        return decision

    async def loop_tick(self) -> GuardDecision:
        await self.runs.advance_merges()  # work the user approved goes before new automatic runs
        decision = await self.tick(allow_start=True)
        # Whatever the guard rails decided: the user wants a reset time after every reset (ADR 0040).
        if await self.collector.ask_reset_time():
            decision = await self.tick(allow_start=True)  # the plan can now see the new window
        return decision

    # ------------------------------------------------------------------ automatic runs (ADR 0017)

    def next_task(self, project_id: str) -> tuple[str | None, tuple[str, ...]]:
        """The task an automatic run would take next here if there were room for it, and the tasks whose
        unmerged work keeps new ones from starting."""
        cands = [c for c in self._startable() if c.project_id == project_id]
        choice = select_task(cands, 100.0, {}).choice
        full = next((c.to_merge for c in cands if c.project_full), ())
        return choice.task_id if choice else None, full

    def candidates(self) -> list[Candidate]:
        """Every open task of every active project, with what selection needs to know about it."""
        with self.sm() as session:
            last_run = {
                (p, t): ts
                for p, t, ts in session.execute(
                    select(RunRow.project_id, RunRow.task_id, func.max(RunRow.created_at)).group_by(
                        RunRow.project_id, RunRow.task_id
                    )
                ).all()
            }
        unmerged = self.runs.unmerged()
        questions = self.inbox.by_task() if self.inbox else {}
        out: list[Candidate] = []
        for prow in self.projects.registry.rows(include_missing=False):
            if prow.status != repo.ProjectStatus.ACTIVE.value:
                continue
            try:
                snap = self.projects.snapshot(prow.id)
            except Exception:
                log.warning("dispatcher.snapshot_failed", project=prow.id)
                continue
            if snap.meta is None or snap.backlog is None or snap.meta.status is not repo.ProjectStatus.ACTIVE:
                continue
            working, to_review = unmerged.working(prow.id), unmerged.to_review(prow.id)
            to_merge = tuple(sorted(unmerged.to_merge(prow.id)))
            for pos, item in enumerate(snap.backlog.items):
                if item.done or item.proposed or "blocked" in item.flags:
                    continue
                key = (prow.id, item.id)
                q = questions.get(key)
                waits = snap.backlog.waits_for(item, working, to_review)
                out.append(
                    Candidate(
                        project_id=prow.id,
                        project_priority=snap.meta.priority,
                        max_share=snap.meta.max_share_of_surplus,
                        task_id=item.id,
                        task_priority=item.priority,
                        position=pos,
                        size=item.size.value if item.size else None,
                        awaiting_review=item.id in to_review,
                        waits_for=waits.open,
                        waits_for_review=waits.review,
                        to_merge=to_merge,
                        question_pending=bool(q and q.pending),
                        answered=bool(
                            q
                            and q.answered_at
                            and (last_run.get(key) is None or q.answered_at >= last_run[key])
                        ),
                    )
                )
        return out

    def spend_7d(self) -> dict[str, float]:
        since = self.clock.now() - timedelta(days=7)
        with self.sm() as session:
            rows = session.execute(
                select(RunRow.project_id, func.sum(RunRow.spent_pct_est))
                .where(RunRow.created_at >= since)
                .group_by(RunRow.project_id)
            ).all()
        return {p: float(v or 0.0) for p, v in rows}

    def _startable(self) -> list[Candidate]:
        """The candidates that are neither running nor waiting after a refused start."""
        now = self.clock.now()
        self._backoff = {k: t for k, t in self._backoff.items() if t > now}
        running = {(r.project_id, r.task_id) for r in self.runs.active_runs()}
        return [
            c
            for c in self.candidates()
            if (c.project_id, c.task_id) not in self._backoff and (c.project_id, c.task_id) not in running
        ]

    def _select(self, room: float) -> tuple[Selection, Idle]:
        """Pick the next task, and note whether automatic runs wait on the user (`status.waiting`)."""
        active = self.runs.active_runs()
        cands = self._startable()
        sel = select_task(cands, room, self.spend_7d())
        proposed = self.projects.proposed()
        why = idle(sel.skipped, len(proposed))
        self._waiting = None
        # With an automatic run still working next to a free slot, the agents are not idle.
        if sel.choice is None and why.user_can_unblock and not any(r.trigger == "auto" for r in active):
            held = {
                (c.project_id, task_id)
                for c in cands
                if not c.waits_for and not c.question_pending
                for task_id in (
                    [c.task_id]
                    if c.awaiting_review
                    else c.waits_for_review or (c.to_merge if c.project_full else ())
                )
            }
            self._waiting = Waiting(
                review=why.review,
                answer=why.answer,
                proposed=why.proposed,
                review_runs=self._review_runs(held),
                proposed_projects=tuple(dict.fromkeys(p.project_id for p in proposed)),
            )
        return sel, why

    async def _start_auto(
        self, allowed: float, week_cap: float | None = None, room: float | None = None
    ) -> tuple[RunRow | None, str]:
        """`allowed` becomes the run's hard stop (shared with runs already working); `room`, its share of it,
        is what the task must fit in."""
        sel, waiting = self._select(room if room is not None else allowed)
        if sel.choice is None:
            self.bus.publish(
                Event(
                    "dispatcher.idle",
                    {
                        "allowed_now": round(allowed, 1),
                        "review": waiting.review,
                        "answer": waiting.answer,
                        "proposed": waiting.proposed,
                        "after": waiting.after,
                        "user_can_unblock": waiting.user_can_unblock,
                    },
                )
            )
            return None, waiting.describe()
        c = sel.choice
        try:
            row = await self.runs.start(
                c.project_id,
                c.task_id,
                trigger="auto",
                budget=allowed,
                mode=c.mode.value,
                weekly_cap=week_cap,
            )
        except PreflightError as exc:
            if not all("in progress" in p for p in exc.problems):
                # A run that started in between (a race) is no reason to hold this task back.
                self._backoff[(c.project_id, c.task_id)] = self.clock.now() + AUTO_BACKOFF
            log.warning(
                "dispatcher.auto_start_refused", project=c.project_id, task=c.task_id, problems=exc.problems
            )
            return None, f"{c.project_id}/{c.task_id} could not start: {exc}"
        log.info(
            "dispatcher.auto_started",
            run=row.id,
            project=c.project_id,
            task=c.task_id,
            mode=c.mode.value,
            budget=allowed,
            room=room,
            why=c.reason,
            skipped=[f"{n}: {w}" for n, w in sel.skipped],
        )
        self.bus.publish(Event("run.changed", {"id": row.id}))
        return row, f"started {run_name(row.id)} on {c.project_id}/{c.task_id} ({c.reason})"

    def _review_runs(self, tasks: set[tuple[str, str]]) -> tuple[int, ...]:
        """Runs awaiting review of these (project, task) pairs, oldest first. Like the Review page, a run that
        was combined with newer work is left out once the combined run waits for review itself."""
        if not tasks:
            return ()
        with self.sm() as session:
            rows = session.execute(
                select(RunRow.id, RunRow.project_id, RunRow.task_id)
                .where(RunRow.state == RunState.AWAITING_FEEDBACK.value)
                .order_by(RunRow.id)
            ).all()
        out: list[int] = []
        for run_id, project_id, task_id in rows:
            if (project_id, task_id) not in tasks:
                continue
            fix = self.runs.fix_of(run_id)
            if fix is None or fix.state != RunState.AWAITING_FEEDBACK.value:
                out.append(run_id)
        return tuple(out)

    def _check_breakers(self) -> None:
        with self.sm() as session:
            rows = session.execute(
                select(RunRow.id, RunRow.project_id, RunRow.state)
                .where(RunRow.state.in_([s.value for s in FINISHED]))
                .order_by(RunRow.id.desc())
                .limit(200)
            ).all()
            settings = {
                r.key: r.value_json
                for r in session.scalars(select(SettingRow).where(SettingRow.key.like("breaker:%")))
            }
        by_project: dict[str, list[FinishedRun]] = {}
        for run_id, project_id, state in rows:
            runs = by_project.setdefault(project_id, [])
            if len(runs) < BREAKER_FAILURES:
                runs.append(FinishedRun(run_id, state == RunState.FAILED.value))
        for project_id, recent in by_project.items():
            key = BREAKER_KEY.format(project_id)
            last = json.loads(settings[key]) if key in settings else None
            if breaker_trips(recent, last):
                self._trip(project_id, max(r.id for r in recent))

    def _trip(self, project_id: str, newest_run: int) -> None:
        with self.sm.begin() as session:
            key = BREAKER_KEY.format(project_id)
            row = session.get(SettingRow, key)
            if row is None:
                session.add(SettingRow(key=key, value_json=json.dumps(newest_run)))
            else:
                row.value_json = json.dumps(newest_run)
        try:
            folder = self.projects.folder(project_id)
            _, h = repo.ProjectFiles(folder).read(repo.DocName.PROJECT)
            self.projects.update_settings(project_id, {"status": repo.ProjectStatus.PAUSED.value}, h)
        except Exception:
            log.exception("dispatcher.breaker_pause_failed", project=project_id)
            return
        self.status.tripped.append(project_id)
        log.warning("dispatcher.breaker_tripped", project=project_id, failures=BREAKER_FAILURES)
        self.bus.publish(
            Event(
                "project.paused",
                {"project_id": project_id, "reason": f"{BREAKER_FAILURES} failed runs in a row"},
            )
        )

    # ------------------------------------------------------------------ pause, resume, opt-in

    async def set_run_while_active(self, enabled: bool) -> bool:
        with self.sm.begin() as session:
            preferences.set_run_while_active(session, enabled)
        log.info("dispatcher.run_while_active", enabled=enabled)
        await self.tick()
        return enabled

    async def set_parallel_runs(self, n: int) -> int:
        with self.sm.begin() as session:
            preferences.set_parallel_runs(session, n)
        log.info("dispatcher.parallel_runs", n=n)
        await self.tick()
        return n

    async def set_reset_message(self, enabled: bool) -> bool:
        with self.sm.begin() as session:
            preferences.set_reset_message(session, enabled)
        log.info("dispatcher.reset_message", enabled=enabled)
        await self.tick()
        return enabled

    async def set_auto(self, enabled: bool) -> bool:
        with self.sm.begin() as session:
            preferences.set_auto_runs(session, enabled)
        log.info("dispatcher.auto_runs", enabled=enabled)
        await self.tick()
        return enabled

    async def set_quiet_hours(self, spec: str | None) -> WorkingHours | None:
        """Raises ValueError for a spec that does not parse."""
        with self.sm.begin() as session:
            hours = preferences.set_quiet_hours(session, spec)
        log.info("dispatcher.quiet_hours", spec=hours.spec if hours else None)
        await self.tick()
        return hours

    async def set_holiday(self, holiday: Holiday | None) -> Holiday | None:
        with self.sm.begin() as session:
            if holiday is None:
                preferences.clear_holiday(session)
            else:
                preferences.set_holiday(session, holiday)
        log.info(
            "dispatcher.holiday",
            start=str(holiday.start) if holiday else None,
            end=str(holiday.end) if holiday else None,
            allow_runs=holiday.allow_runs if holiday else None,
        )
        await self.tick()
        return holiday

    async def pause(self, duration: timedelta | None, reason: str = "") -> control.PauseState:
        with self.sm.begin() as session:
            state = control.set_pause(session, self.clock.now(), duration, reason)
        log.info("dispatcher.paused", until=str(state.until), indefinite=state.indefinite, reason=reason)
        await self.tick()
        return state

    async def resume(self) -> bool:
        with self.sm.begin() as session:
            had = control.clear_pause(session)
        log.info("dispatcher.resumed", had_pause=had)
        await self.tick()
        return had
