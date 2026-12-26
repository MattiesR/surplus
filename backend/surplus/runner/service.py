"""Run service: drives one agent run through the state machine (plan §7.5, §8). The I/O shell of the runner.

Pipeline: preflight → prepare (bundle snapshot, clone, branch, prompt, container) → run the CLI and stream its
output → wrap up (commit leftovers inside the container, fetch the branch into the project) → verify (the
project's test command inside the same container, and for projects that ask for it a second agent that tries
the work) → report (validated JSON, one repair turn, fallback) →
awaiting feedback (the user merges or discards; agents never do).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import shutil
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from functools import partial
from pathlib import Path
from typing import Any

import structlog
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, sessionmaker

from surplus import preferences
from surplus.clock import Clock
from surplus.collector.jsonl import UsageTag
from surplus.collector.store import (
    ingest_logs,
    insert_readings,
    latest_cost_model,
    latest_readings,
    other_usage,
    run_usage,
)
from surplus.config import Paths, Settings
from surplus.db.models import RunRow
from surplus.domain.events import Event, EventBus
from surplus.domain.models import FIVE_HOUR
from surplus.files import RefusedError
from surplus.optimizer import control
from surplus.predictor.spend import run_spend
from surplus.projects import references, repo
from surplus.projects.backlog import Backlog, BacklogItem, Size, resolve_ref, same_work
from surplus.projects.registry import ProjectRegistry
from surplus.projects.service import InvalidDocumentError, ProjectService
from surplus.runner import auto_merge, gitops, media, prompt, report
from surplus.runner.container import TOKEN_ENV, ContainerRuntime, RunContainerSpec, image_problem, instance_id
from surplus.runner.guard import Limits, budget_pct, over_limit
from surplus.runner.state import ACTIVE, ExitReason, Rating, RunState, Unmerged, recover, transition
from surplus.runner.stream import LogEntry, Rise, StreamState, handle_line, reading_rise

log = structlog.get_logger(__name__)

S = RunState
INGEST_EVERY_SECONDS = 30
# The checker (ADR 0064): one round per run, inside the run's own hard stops.
CHECK_MODEL = "sonnet"
CHECK_MAX_TURNS = 30
MIN_FREE_GB = 5  # one run can take 1 GB, and a full disk also breaks the database and the logs
CHECK_TIMEOUT_MINUTES = 15
# Inside the container, git must not run the agent's hooks or fsmonitor (they would hang or mislead).
IN_CONTAINER_GIT = ["git", "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false"]


class PreflightError(Exception):
    def __init__(self, problems: list[str]) -> None:
        super().__init__("; ".join(problems))
        self.problems = problems


class RunNotFoundError(KeyError):
    pass


class RunActionError(ValueError):
    pass


class ConflictingRunError(RunActionError):
    """The run conflicts with newer commits; an agent can combine them (ADR 0037)."""


class UnsavedWorkError(RunActionError):
    """The user's uncommitted changes are in the way; they may agree to commit those first."""

    def __init__(self, message: str, files: list[str]) -> None:
        super().__init__(message)
        self.files = files


MERGE_MODE = "merge"  # `run.mode` of a run that solves conflicts
MERGING = "merging"  # `run.resolution` while the user's Merge waits for that
SOURCE_ROOT = Path(__file__).resolve().parents[3]


@dataclass(frozen=True)
class Preflight:
    problems: list[str]
    warnings: list[str]
    budget_pct: float | None
    model: str
    max_turns: int
    effort: str | None = None
    cap_five_hour_pct: float = 85.0
    cap_weekly_pct: float = 90.0
    timeout_minutes: int = 45

    @property
    def ok(self) -> bool:
        return not self.problems


@dataclass
class _Live:
    """In-memory state of a run that is being driven."""

    stop_reason: ExitReason | None = None
    stop_detail: str | None = None
    limits: Limits | None = None
    saved: bool = False  # its branch is in the project, so the clone is not needed after the run
    checking: bool = False  # the checker works: the run is `verifying`, but it can be stopped like an agent
    seq: int = 0
    stream: StreamState = field(default_factory=StreamState)


def run_name(run_id: int) -> str:
    return f"r{run_id}"


# A run stopped for one of these reasons may be continued, but only when the user allows it (ADR 0008).
# Stops that are the user's (or the guard rails' on the user's behalf), not a failure.
GUARD_STOPS = frozenset({ExitReason.USER_STOP, ExitReason.PAUSED, ExitReason.USER_ACTIVE})
CONTINUABLE = frozenset(
    {
        ExitReason.BUDGET.value,
        ExitReason.MAX_TURNS.value,
        ExitReason.TIMEOUT.value,
        ExitReason.USER_ACTIVE.value,
        ExitReason.PAUSED.value,
    }
)


def can_continue(row: RunRow) -> bool:
    return (
        row.state == RunState.AWAITING_FEEDBACK.value
        and row.exit_reason in CONTINUABLE
        and bool(row.session_id)
    )


def can_undo(row: RunRow) -> bool:
    """Whether Surplus knows the commit that merged this run."""
    return row.state == RunState.DONE.value and row.resolution == "merged" and row.merge_sha is not None


def _add_suggestions(doc: Backlog, suggestions: list[report.Suggestion], limit: int | None) -> None:
    """Add an agent's suggestions as proposals, except those that are already there, and at most `limit`. A
    dependency that cannot be kept becomes a note on the proposal, so the user sees it before accepting."""
    new: list[tuple[BacklogItem, report.Suggestion]] = []
    ids: list[str] = []  # per suggestion, the task it became or already was
    # The parts of a split task may look alike, and none may get lost: only the very same title counts there.
    same = same_work if limit is not None else lambda a, b: a.lower().split() == b.lower().split()
    for sug in suggestions:
        there = next((i.id for i in doc.items if same(i.title, sug.title)), None)
        if there:
            log.info("run.suggestion_known", title=sug.title, task=there)
        if there is None and limit is not None and len(new) >= limit:
            log.info("run.suggestion_left_out", title=sug.title)
            there = ""  # what waits for it gets a note
        if there is None:
            item = BacklogItem(
                id=doc.next_id(), title=sug.title, priority=2, size=Size(sug.size), flags=["proposed"]
            )
            new.append((doc.add(item), sug))
            there = item.id
        ids.append(there)
    for item, sug in new:
        lost: list[str] = []
        for ref in sug.after:
            before = list(item.after)
            try:
                item.after = list(dict.fromkeys([*before, resolve_ref(ref, ids)]))
                item.validate()
                doc.check_dependencies()
            except ValueError:
                item.after = before
                lost.append(ref)
        if lost:
            refs = ", ".join(lost)
            item.notes.append(f"  The agent also wanted this to wait for {refs}, but that is not possible.")


class RunService:
    def __init__(
        self,
        sm: sessionmaker[Session],
        paths: Paths,
        settings: Settings,
        clock: Clock,
        bus: EventBus,
        registry: ProjectRegistry,
        projects: ProjectService,
        runtime: ContainerRuntime,
        token: Callable[[], str | None],
        claude_bin: Callable[[], Path | None],
        new_code: Callable[[], str | None] = lambda: None,
    ) -> None:
        self.sm, self.paths, self.settings, self.clock, self.bus = sm, paths, settings, clock, bus
        self.registry, self.projects, self.runtime = registry, projects, runtime
        self._token = token
        self._claude_bin = claude_bin
        self.new_code = new_code  # why no run may start on this server's old code, or None (ADR 0061)
        self.restarting = False  # Surplus asked for its own restart: begin nothing that would be cut off
        self._tasks: dict[int, asyncio.Task[None]] = {}
        self._live: dict[int, _Live] = {}
        self._ending: set[int] = set()  # merge runs that have ended, whose merge Surplus is finishing
        self._start_lock = asyncio.Lock()
        self._merge_lock = asyncio.Lock()
        self._advance_lock = asyncio.Lock()
        self.merge_waits: dict[int, str] = {}  # merging run -> why no agent may combine it yet
        self.merge_after: dict[int, int] = {}  # merging run -> the combined run it waits for (ADR 0066)
        self._closing = False
        self.limits = Limits(settings.run_max_five_hour_pct, settings.run_max_weekly_pct)
        self.instance = instance_id(paths.data_dir)

    def container_name(self, run_id: int) -> str:
        return f"surplus-run-{self.instance}-{run_id}"

    # ------------------------------------------------------------------ queries

    def run_dir(self, run_id: int) -> Path:
        return self.paths.runs_dir / run_name(run_id)

    def get(self, run_id: int) -> RunRow:
        with self.sm() as session:
            row = session.get(RunRow, run_id)
            if row is None:
                raise RunNotFoundError(run_id)
            session.expunge(row)
            return row

    def list_runs(self, project_id: str | None = None, limit: int = 50) -> list[RunRow]:
        with self.sm() as session:
            stmt = select(RunRow).order_by(RunRow.id.desc()).limit(limit)
            if project_id:
                stmt = stmt.where(RunRow.project_id == project_id)
            rows = list(session.scalars(stmt))
            for r in rows:
                session.expunge(r)
            return rows

    def latest_per_project(self) -> dict[str, RunRow]:
        """The most recent run of every project (for the project cards)."""
        with self.sm() as session:
            newest = (
                select(RunRow.project_id, func.max(RunRow.id).label("id"))
                .group_by(RunRow.project_id)
                .subquery()
            )
            rows = list(session.scalars(select(RunRow).join(newest, RunRow.id == newest.c.id)))
            for r in rows:
                session.expunge(r)
        return {r.project_id: r for r in rows}

    def active_runs(self) -> list[RunRow]:
        with self.sm() as session:
            rows = list(session.scalars(select(RunRow).where(RunRow.state.in_([s.value for s in ACTIVE]))))
            for r in rows:
                session.expunge(r)
        return rows

    def active_count(self) -> int:
        with self.sm() as session:
            return len(
                list(session.scalars(select(RunRow.id).where(RunRow.state.in_([s.value for s in ACTIVE]))))
            )

    def busy(self) -> list[str]:
        """What a restart would cut off, in words: runs (with what follows their end) and merges."""
        out: list[str] = []
        if n := max(self.active_count(), len(self._tasks), len(self._ending)) or int(
            self._start_lock.locked()
        ):
            out.append("an agent run" if n == 1 else f"{n} agent runs")
        if self._merge_lock.locked() or self._advance_lock.locked():
            out.append("a merge")
        return out

    def log_entries(self, run_id: int, after: int = 0) -> list[dict[str, Any]]:
        path = self.run_dir(run_id) / "log.jsonl"
        if not path.is_file():
            return []
        out = []
        for line in path.read_text(encoding="utf-8").splitlines():
            with contextlib.suppress(json.JSONDecodeError):
                entry = json.loads(line)
                if entry.get("seq", 0) > after:
                    out.append(entry)
        return out

    def test_output(self, run_id: int) -> str:
        path = self.run_dir(run_id) / "tests.txt"
        return path.read_text(encoding="utf-8", errors="replace") if path.is_file() else ""

    def diff(self, run_id: int) -> tuple[str, bool]:
        row = self.get(run_id)
        if not (row.branch and row.base_sha and row.head_sha):
            return "", False
        folder = self.projects.folder(row.project_id)
        if not gitops.branch_exists(folder, row.branch):
            return "", False
        return gitops.diff(folder, row.base_sha, row.branch)

    # ------------------------------------------------------------------ preflight

    def project_limits(self, meta: repo.ProjectMeta | None, weekly_cap: float | None = None) -> Limits:
        """The project's hard stops (ADR 0008), else the global ones.

        `weekly_cap` is the plan's weekly hard stop for an automatic run (the user's weekly target, ADR 0021):
        it replaces the global default, but a stricter cap in project.md still wins.
        """
        five = meta.max_five_hour_pct if meta and meta.max_five_hour_pct is not None else None
        week = meta.max_weekly_pct if meta and meta.max_weekly_pct is not None else None
        default_week = weekly_cap if weekly_cap is not None else self.settings.run_max_weekly_pct
        return Limits(
            five if five is not None else self.settings.run_max_five_hour_pct,
            min(week, default_week) if week is not None else default_week,
        )

    def preflight(
        self,
        project_id: str,
        task_id: str,
        model: str | None = None,
        effort: str | None = None,
        weekly_cap: float | None = None,
    ) -> Preflight:
        problems: list[str] = []
        warnings: list[str] = []
        snap = self.projects.snapshot(project_id)
        meta = snap.meta
        chosen_model = model or (meta.model if meta else "sonnet")
        chosen_effort = effort or (meta.effort if meta else None)
        limits = self.project_limits(meta, weekly_cap)
        if meta is None:
            problems.append("project.md has errors; fix them first")
        elif meta.status != repo.ProjectStatus.ACTIVE:
            problems.append(f"the project is {meta.status.value}")
        if snap.backlog is None:
            problems.append("backlog.md has errors; fix them first")
        else:
            try:
                task = snap.backlog.get(task_id)
            except KeyError:
                problems.append(f"no task {task_id} in backlog.md")
            else:
                if task.done:
                    problems.append(f"{task_id} is already done")
                if task.proposed:
                    problems.append(f"{task_id} is a proposal; accept it first")
                if "blocked" in task.flags:
                    problems.append(f"{task_id} is blocked")
                if waits := self.waits_for(project_id, snap.backlog, task):
                    # The user may still decide to start it; `start` refuses it for an automatic run.
                    warnings.append(waits)
                if any(r.project_id == project_id and r.task_id == task.id for r in self.active_runs()):
                    problems.append(f"a run of {task_id} is already in progress")
                if task.size is Size.L:
                    warnings.append(
                        f"{task_id} is large; the agent will do a first slice and suggest the rest"
                    )
        state = gitops.repo_state(snap.root)
        if state.head_sha is None:
            problems.append("the repository has no commits yet; make a first commit")
        elif clone := gitops.clone_problem(snap.root):
            problems.append(clone)
        if state.dirty_files:
            warnings.append(
                f"uncommitted changes ({', '.join(state.dirty_files[:3])}) are not included: "
                "the agent works from HEAD"
            )
        problems += self._runtime_problems(limits)
        if chosen_model == "opus":
            warnings.append("opus uses the limits much faster than sonnet")
        if chosen_effort in ("xhigh", "max"):
            warnings.append(f"effort {chosen_effort} spends many more tokens per turn")
        return Preflight(
            problems,
            warnings,
            budget_pct(self.latest_readings(), limits),
            chosen_model,
            meta.max_turns if meta and meta.max_turns else self.settings.default_max_turns,
            chosen_effort,
            limits.max_five_hour_pct,
            limits.max_weekly_pct,
            meta.run_timeout_minutes
            if meta and meta.run_timeout_minutes
            else self.settings.run_timeout_minutes,
        )

    def unmerged(self) -> Unmerged:
        """The tasks whose work is not in the project yet, although they may already be ticked off."""
        with self.sm() as session:
            rows = session.execute(
                select(RunRow.project_id, RunRow.task_id, RunRow.state, RunRow.head_sha).where(
                    RunRow.state.in_([s.value for s in (*ACTIVE, S.AWAITING_FEEDBACK)])
                )
            ).all()
        tasks = [(p, t, state == S.AWAITING_FEEDBACK.value, bool(sha)) for p, t, state, sha in rows if t]
        return Unmerged(
            frozenset((p, t) for p, t, waiting, _ in tasks if not waiting),
            frozenset((p, t) for p, t, waiting, _ in tasks if waiting),
            frozenset((p, t) for p, t, waiting, commits in tasks if waiting and commits),
        )

    def waits_for(self, project_id: str, backlog: Backlog, task: BacklogItem) -> str | None:
        """What this task still waits for (ADR 0060), as a sentence; None when it may start."""
        unmerged = self.unmerged()
        waits = backlog.waits_for(task, unmerged.working(project_id), unmerged.to_review(project_id))
        parts = [f"{', '.join(waits.open)} to be done"] if waits.open else []
        parts += [f"your review of the work on {', '.join(waits.review)}"] if waits.review else []
        return f"{task.id} waits for {' and for '.join(parts)}" if parts else None

    def _runtime_problems(self, limits: Limits) -> list[str]:
        """Checks shared by every new run, also a continuation or merge run: Surplus's own code, concurrency,
        limits, token, CLI."""
        problems: list[str] = []
        if new_code := self.new_code():
            problems.append(new_code)
        free = shutil.disk_usage(self.paths.data_dir).free / 1e9
        if free < MIN_FREE_GB:
            problems.append(f"the disk is almost full ({free:.1f} GB left; a run needs {MIN_FREE_GB} GB)")
        with self.sm() as session:
            pause = control.get_pause(session, self.clock.now())
        if pause is not None:
            problems.append(f"Surplus is {pause.describe()}; resume first")
        limit = self.parallel_limit()
        if (n := self.active_count()) >= limit:
            problems.append(
                "another run is in progress"
                if limit == 1
                else f"{n} runs are in progress (at most {limit} at once; change it under Agent runs)"
            )
        readings = self.latest_readings()
        if not self.resets_fresh():
            problems.append(
                "no fresh reset times from Claude (older than 1 h); runs pause until the probe succeeds"
            )
        reason = over_limit(readings, limits)
        if reason:
            problems.append(f"limit: {reason}")
        if not any(r.bucket == FIVE_HOUR for r in readings):
            problems.append("no 5-hour reading yet; run a probe first")
        if self._token() is None:
            problems.append(
                "no CLAUDE_CODE_OAUTH_TOKEN in ~/.config/surplus/secrets.env (run `claude setup-token`)"
            )
        if self._claude_bin() is None:
            problems.append("the Claude CLI binary was not found on the host")
        return problems

    def parallel_limit(self) -> int:
        """Runs that may work at once: the user's setting (ADR 0024), else the configured default."""
        with self.sm() as session:
            return preferences.parallel_runs(session, self.settings.max_concurrent_runs)

    def latest_readings(self) -> list[Any]:
        with self.sm() as session:
            return latest_readings(session)

    def resets_fresh(self) -> bool:
        from surplus.collector import reset_watcher
        from surplus.collector.store import latest_reset_reading

        with self.sm() as session:
            return reset_watcher.reset_times_fresh(latest_reset_reading(session), self.clock.now())

    # ------------------------------------------------------------------ commands

    async def start(
        self,
        project_id: str,
        task_id: str,
        model: str | None = None,
        max_turns: int | None = None,
        effort: str | None = None,
        trigger: str = "manual",
        budget: float | None = None,
        mode: str = "work",
        weekly_cap: float | None = None,
    ) -> RunRow:
        """Start a run. `budget` (pp of the 5-hour window, the planner's allowed_now) lowers the run's hard
        stop to the current usage plus the budget, so the live enforcement stops it there. `weekly_cap` is the
        plan's weekly hard stop (automatic runs only)."""
        async with self._start_lock:
            if problem := await image_problem(self.runtime, self.settings.runner_image):
                raise PreflightError([problem])
            pf = await asyncio.to_thread(self.preflight, project_id, task_id, model, effort, weekly_cap)
            if not pf.ok:
                raise PreflightError(pf.problems)
            snap = self.projects.snapshot(project_id)
            assert snap.backlog is not None
            task = snap.backlog.get(task_id)
            if trigger == "auto" and (waits := self.waits_for(project_id, snap.backlog, task)):
                raise PreflightError([waits])
            now = self.clock.now()
            cap, run_budget = pf.cap_five_hour_pct, pf.budget_pct
            if budget is not None:
                used = next((r.used_pct for r in self.latest_readings() if r.bucket == FIVE_HOUR), None)
                if used is not None:
                    cap = min(cap, used + max(0.0, budget))
                run_budget = min(run_budget, budget) if run_budget is not None else budget
            with self.sm.begin() as session:
                row = RunRow(
                    project_id=project_id,
                    task_id=task.id,
                    task_title=task.title,
                    state=S.QUEUED.value,
                    model=pf.model,
                    max_turns=max_turns or pf.max_turns,
                    budget_pct=run_budget,
                    effort=pf.effort,
                    cap_five_hour_pct=cap,
                    cap_weekly_pct=pf.cap_weekly_pct,
                    timeout_minutes=pf.timeout_minutes,
                    trigger=trigger,
                    mode=mode,
                    commits=0,
                    base_dirty=any("uncommitted" in w for w in pf.warnings),
                    created_at=now,
                    updated_at=now,
                )
                session.add(row)
                session.flush()
                run_id = row.id
            log.info(
                "run.queued",
                run=run_id,
                project=project_id,
                task=task_id,
                model=pf.model,
                effort=pf.effort,
                cap_five_hour_pct=cap,
                budget_pct=run_budget,
                trigger=trigger,
                mode=mode,
            )
            self._live[run_id] = _Live()
            self._publish_changed(run_id)
            self._tasks[run_id] = asyncio.create_task(self._drive(run_id), name=f"run-{run_id}")
            return self.get(run_id)

    async def continue_run(self, run_id: int, max_five_hour_pct: float) -> RunRow:
        """The user allowed a run that hit its cap (or its turn or time limit) to go on (ADR 0008).

        Starts a continuation: a new run that resumes the parent's Claude session on the parent's branch, with
        the hard stop the user chose. The parent is closed as `continued`; its branch lives on in the child.
        """
        async with self._start_lock:
            parent = self.get(run_id)
            if not can_continue(parent):
                raise RunActionError(
                    f"run {run_name(run_id)} cannot be continued (only a run stopped by its cap, turn or "
                    "time limit, and waiting for feedback, can)"
                )
            if problem := await image_problem(self.runtime, self.settings.runner_image):
                raise PreflightError([problem])
            snap = self.projects.snapshot(parent.project_id)
            limits = Limits(max_five_hour_pct, self.project_limits(snap.meta).max_weekly_pct)
            five_now = next((r.used_pct for r in self.latest_readings() if r.bucket == FIVE_HOUR), None)
            problems = self._runtime_problems(limits)
            if five_now is not None and max_five_hour_pct <= five_now:
                problems.insert(
                    0,
                    f"the new hard stop ({max_five_hour_pct:.0f}%) must be above the current {five_now:.0f}%",
                )
            if problems:
                raise PreflightError(problems)
            pcfg = self.run_dir(run_id) / "claude"
            now = self.clock.now()
            with self.sm.begin() as session:
                row = RunRow(
                    project_id=parent.project_id,
                    task_id=parent.task_id,
                    task_title=parent.task_title,
                    state=S.QUEUED.value,
                    model=parent.model,
                    max_turns=parent.max_turns,
                    budget_pct=budget_pct(self.latest_readings(), limits),
                    effort=parent.effort,
                    cap_five_hour_pct=max_five_hour_pct,
                    cap_weekly_pct=limits.max_weekly_pct,
                    timeout_minutes=parent.timeout_minutes,
                    parent_run_id=parent.id,
                    mode=MERGE_MODE if parent.mode == MERGE_MODE else "work",
                    session_id=parent.session_id,
                    branch=parent.branch,
                    base_branch=parent.base_branch,
                    base_sha=parent.base_sha,
                    commits=0,
                    base_dirty=False,
                    created_at=now,
                    updated_at=now,
                )
                session.add(row)
                session.flush()
                child_id = row.id
            # The child resumes the parent's session: copy its CLI config dir (session transcript included).
            if pcfg.is_dir():
                await asyncio.to_thread(
                    shutil.copytree, pcfg, self.run_dir(child_id) / "claude", dirs_exist_ok=True
                )
            # Its report covers the whole task, so it also needs the files made so far. Moved, not copied: a
            # copy would follow links the agent made.
            with contextlib.suppress(OSError):
                self.run_dir(child_id).mkdir(parents=True, exist_ok=True)
                (self.run_dir(run_id) / "media").rename(self.run_dir(child_id) / "media")
            self._log(
                run_id, "surplus", f"continued as {run_name(child_id)} (hard stop {max_five_hour_pct:.0f}%)"
            )
            self._finish_feedback(run_id, "continued")
            log.info(
                "run.continued",
                parent=run_id,
                run=child_id,
                cap_five_hour_pct=max_five_hour_pct,
                five_hour_now=five_now,
                reason=parent.exit_reason,
            )
            self._live[child_id] = _Live()
            self._publish_changed(child_id)
            self._tasks[child_id] = asyncio.create_task(self._drive(child_id), name=f"run-{child_id}")
            return self.get(child_id)

    def continuation_of(self, run_id: int) -> int | None:
        with self.sm() as session:
            return session.scalar(select(RunRow.id).where(RunRow.parent_run_id == run_id).limit(1))

    async def stop(
        self, run_id: int, reason: ExitReason = ExitReason.USER_STOP, detail: str | None = None
    ) -> None:
        """Ask the agent to wrap up: its work is still committed, verified and reported."""
        live = self._live.get(run_id)
        row = self.get(run_id)
        if live is None or not (
            live.checking or row.state in (S.QUEUED.value, S.PREPARING.value, S.RUNNING.value)
        ):
            raise RunActionError(f"run {run_name(run_id)} is not running")
        if live.stop_reason is None:
            live.stop_reason, live.stop_detail = reason, detail
            self._log(run_id, "surplus", f"stop requested: {detail or reason.value}")
            if row.container and (live.checking or row.state == S.RUNNING.value):
                await self.runtime.signal_agent(row.container)

    async def cancel(self, run_id: int) -> None:
        """Stop now without a report. The clone stays on disk; the branch is not brought back."""
        task = self._tasks.get(run_id)
        if task is None or task.done():
            raise RunActionError(f"run {run_name(run_id)} is not active")
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        if self.get(run_id).state == S.QUEUED.value:  # cancelled before its first step: `_drive` never ran
            self._tasks.pop(run_id, None)
            self._live.pop(run_id, None)
            self._update(
                run_id, state=S.CANCELLED, exit_reason=ExitReason.USER_STOP, ended_at=self.clock.now()
            )

    async def merge(self, run_id: int, save_local: bool = False, by_itself: bool = False) -> RunRow:
        """Merge a run's branch. With `save_local`, the user's uncommitted changes in the same files are
        committed first (only ever when the user said so). `by_itself` first asks whether that is safe, here
        inside the lock: of two runs that end together, the second must see the first one's merge."""
        async with self._merge_lock:
            if self.restarting:
                raise RunActionError("Surplus is restarting to use its new code; try again in a moment")
            row = self.get(run_id)
            if row.state != S.AWAITING_FEEDBACK.value or not row.branch:
                raise RunActionError("only a finished run with a branch can be merged")
            if not row.head_sha:
                raise RunActionError("the run made no commits; discard it instead")
            if by_itself and (why := await asyncio.to_thread(self._auto_merge_problem, row)):
                raise RunActionError(why)
            folder = self.projects.folder(row.project_id)
            title = f"{row.task_id} {row.task_title or ''}".strip()
            msg = f"Merge {row.branch} (Surplus run {run_name(run_id)}: {title})"
            try:
                if save_local:
                    note = f"Save my changes before merging Surplus run {run_name(run_id)}"
                    await asyncio.to_thread(gitops.save_local, folder, row.branch, note)
                sha = await asyncio.to_thread(gitops.merge, folder, row.branch, row.base_branch, msg)
            except gitops.MergeConflictError as exc:
                raise ConflictingRunError(str(exc)) from exc
            except gitops.LocalChangesError as exc:
                raise UnsavedWorkError(str(exc), exc.files) from exc
            except gitops.GitError as exc:
                raise RunActionError(str(exc)) from exc
            log.info("run.merged", run=run_id, branch=row.branch, sha=sha)
            # Not when it was merged by hand before: `sha` is then just the newest commit.
            if await asyncio.to_thread(gitops.merged_commit, folder, sha) == row.head_sha:
                self._update(run_id, merge_sha=sha, auto_merged=by_itself)
            self._finish_feedback(run_id, "merged")
            # A run that solved conflicts contains the runs it was started for.
            for older in self._merge_ancestors(row):
                if older.state == S.AWAITING_FEEDBACK.value:
                    self._finish_feedback(older.id, "merged")
        return self.get(run_id)

    # ------------------------------------------------------------------ merging by itself (ADR 0067)

    def checked_runs(self) -> int:
        """Runs a second agent has tried to the end, over all projects."""
        with self.sm() as session:
            stmt = select(func.count()).where(
                func.json_extract(RunRow.check_json, "$.status") != "not_checked"
            )
            return session.scalar(stmt) or 0

    async def _auto_merge(self, run_id: int) -> None:
        """Merge a run that just finished when its project asks for that and nothing speaks against it."""
        row = self.get(run_id)
        meta = self.projects.snapshot(row.project_id).meta
        if meta is None or not meta.auto_merge or row.mode != "work" or not row.head_sha:
            return
        try:
            await self.merge(run_id, by_itself=True)
            self._log(run_id, "surplus", "merged by Surplus: checked, tested and nothing in the way")
        except RunActionError as exc:
            log.info("run.not_auto_merged", run=run_id, reason=str(exc))
            self._log(run_id, "surplus", f"not merged by itself: {exc}")

    def _auto_merge_problem(self, row: RunRow) -> str | None:
        folder = self.projects.folder(row.project_id)
        if not (row.base_sha and row.base_branch and row.head_sha):
            return "the project was on a detached HEAD"
        tip = gitops.git(folder, "rev-parse", "--verify", f"refs/heads/{row.base_branch}", check=False)
        rep = report.RunReport.model_validate_json(row.report_json) if row.report_json else None
        return auto_merge.why_not(
            auto_merge.Finished(
                check=report.Check.model_validate_json(row.check_json).status if row.check_json else None,
                tests=row.verified_tests,
                questions=len(rep.questions) if rep else 1,
                checked_runs=self.checked_runs(),
                own_source=folder.resolve() == SOURCE_ROOT,
                base_moved=tip.strip() != row.base_sha,
                files=gitops.files_between(folder, row.base_sha, row.head_sha),
            )
        )

    async def undo_merge(self, run_id: int) -> RunRow:
        """Take a merged run out of the project again, with a new commit. Its task goes back to the proposals:
        an agent must not start on it before the user has said what was wrong."""
        async with self._merge_lock:
            if self.restarting:
                raise RunActionError("Surplus is restarting to use its new code; try again in a moment")
            row = self.get(run_id)
            if not can_undo(row) or not row.merge_sha or not row.base_branch:
                raise RunActionError("only a run that Surplus merged can be undone")
            folder = self.projects.folder(row.project_id)
            title = f"{row.task_id} {row.task_title or ''}".strip()
            msg = f"Undo the merge of {row.branch} (Surplus run {run_name(run_id)}: {title})"
            try:
                sha = await asyncio.to_thread(gitops.undo_merge, folder, row.merge_sha, row.base_branch, msg)
            except gitops.GitError as exc:
                raise RunActionError(f"Not undone: {exc}") from exc
            log.info("run.undone", run=run_id, sha=sha, auto_merged=row.auto_merged)
            self._update(run_id, resolution="undone")
            for older in self._merge_ancestors(row):  # their work came in with this merge
                if older.resolution == "merged" and older.merge_sha is None:
                    self._update(older.id, resolution="undone")

            def reopen(doc: Backlog) -> None:
                with contextlib.suppress(KeyError):
                    task = doc.get(row.task_id or "")
                    task.done = False
                    task.flags = [*(f for f in task.flags if f != "proposed"), "proposed"]
                    task.notes.append(f"  The work of {run_name(run_id)} was merged and then undone.")

            try:
                await asyncio.to_thread(self.projects.edit_backlog_latest, row.project_id, reopen)
            except (repo.ConflictError, InvalidDocumentError, ValueError) as exc:
                log.warning("run.backlog_update_failed", project=row.project_id, error=str(exc))
        return self.get(run_id)

    # ------------------------------------------------------------------ conflicts (ADR 0037)

    async def merge_or_fix(self, run_id: int, save_local: bool = False) -> RunRow:
        """The user pressed Merge. When newer work is in the way, the request is remembered (`resolution` is
        "merging" while the run still waits) and an agent combines the two, now or as soon as one may run."""
        row = self.get(run_id)
        if fix := self.fix_of(run_id):
            if fix.state == S.AWAITING_FEEDBACK.value:
                raise RunActionError(f"{run_name(fix.id)} already contains this work; merge that one")
            return row
        try:
            return await self.merge(run_id, save_local)
        except ConflictingRunError as exc:
            log.info("run.merge_conflict", run=run_id, detail=str(exc))
            self._log(run_id, "surplus", f"{exc}; an agent will combine them")
            self._update(run_id, resolution=MERGING, error=None)
        await self.advance_merges()
        return self.get(run_id)

    def _merge_ancestors(self, row: RunRow) -> list[RunRow]:
        out: list[RunRow] = []
        while row.mode == MERGE_MODE and row.parent_run_id is not None:
            row = self.get(row.parent_run_id)
            out.append(row)
        return out

    def fix_of(self, run_id: int) -> RunRow | None:
        """The run that is combining this one with newer work, or has done so and waits for a review."""
        open_states = [s.value for s in (*ACTIVE, S.AWAITING_FEEDBACK)]
        with self.sm() as session:
            stmt = select(RunRow).where(RunRow.mode == MERGE_MODE, RunRow.state.in_(open_states))
            rows = list(session.scalars(stmt.order_by(RunRow.id.desc())))
            session.expunge_all()
            # All links at once: the Review page asks this for every run, and a query per ancestor was slow.
            links = select(RunRow.id, RunRow.parent_run_id).where(RunRow.mode == MERGE_MODE)
            made_for = {child: parent for child, parent in session.execute(links)}
        for r in rows:
            at: int | None = r.id
            while at is not None:
                at = made_for.get(at)
                if at == run_id:
                    return r
        return None

    def _comes_first(self, row: RunRow) -> int | None:
        """The run that must be merged or discarded before an agent combines `row` with newer work (ADR 0066):
        another combined run of the project that works, or waits for the user and still merges cleanly.
        Merging it changes what `row` has to be combined with. An outdated one holds nothing up, because two
        of those would wait for each other forever."""
        own = {row.id, *(a.id for a in self._merge_ancestors(row))}
        open_states = [s.value for s in (*ACTIVE, S.AWAITING_FEEDBACK)]
        with self.sm() as session:
            stmt = select(RunRow).where(
                RunRow.mode == MERGE_MODE,
                RunRow.project_id == row.project_id,
                RunRow.state.in_(open_states),
                RunRow.id.not_in(own),
            )
            others = list(session.scalars(stmt.order_by(RunRow.id)))
            session.expunge_all()
        folder = self.projects.folder(row.project_id)
        for o in others:
            if o.state != S.AWAITING_FEEDBACK.value:
                return o.id
            if self.fix_of(o.id) or not (o.head_sha and o.branch and o.base_branch):
                continue
            if gitops.merges_cleanly(folder, o.base_branch, o.branch):
                return o.id
        return None

    async def advance_merges(self) -> None:
        """Carry on with merges the user asked for: called on the click and by every dispatcher tick."""
        if self.restarting:
            return  # they are stored, so the restarted server goes on with them
        async with self._advance_lock:
            with self.sm() as session:
                stmt = select(RunRow.id).where(
                    RunRow.state == S.AWAITING_FEEDBACK.value, RunRow.resolution == MERGING
                )
                ids = list(session.scalars(stmt.order_by(RunRow.id)))
            self.merge_after = {run: first for run, first in self.merge_after.items() if run in ids}
            self.merge_waits = {run: why for run, why in self.merge_waits.items() if run in ids}
            for run_id in ids:
                if self.fix_of(run_id):
                    continue
                try:
                    await self.merge(run_id)  # the conflict may be gone by now
                    self._publish_reported(run_id)
                except ConflictingRunError:
                    first = await asyncio.to_thread(self._comes_first, self.get(run_id))
                    if first != self.merge_after.pop(run_id, None):
                        log.info("run.fix_after", run=run_id, first=first)
                        self._publish_changed(run_id)
                    if first is not None:
                        self.merge_after[run_id] = first
                        continue
                    try:
                        await self._start_fix(run_id)
                        self.merge_waits.pop(run_id, None)
                    except PreflightError as exc:
                        if self.merge_waits.get(run_id) != exc.problems[0]:
                            self.merge_waits[run_id] = exc.problems[0]
                            log.info("run.fix_waits", run=run_id, problems=exc.problems)
                            self._publish_changed(run_id)
                except Exception as exc:  # one broken project must not hold up the others
                    log.warning("run.merge_stopped", run=run_id, error=str(exc))
                    self._update(run_id, resolution=None, error=f"Not merged: {exc}")

    async def _start_fix(self, run_id: int) -> None:
        async with self._start_lock:
            parent = self.get(run_id)
            meta = self.projects.snapshot(parent.project_id).meta
            limits = self.project_limits(meta)
            problems = self._runtime_problems(limits)
            if problem := await image_problem(self.runtime, self.settings.runner_image):
                problems.append(problem)
            if problems:
                raise PreflightError(problems)
            now = self.clock.now()
            with self.sm.begin() as session:
                row = RunRow(
                    project_id=parent.project_id,
                    task_id=parent.task_id,
                    task_title=parent.task_title,
                    state=S.QUEUED.value,
                    model=parent.model,
                    max_turns=parent.max_turns,
                    budget_pct=budget_pct(self.latest_readings(), limits),
                    effort=parent.effort,
                    cap_five_hour_pct=limits.max_five_hour_pct,
                    cap_weekly_pct=limits.max_weekly_pct,
                    timeout_minutes=parent.timeout_minutes,
                    parent_run_id=parent.id,
                    base_branch=parent.base_branch,
                    mode=MERGE_MODE,
                    commits=0,
                    base_dirty=False,
                    created_at=now,
                    updated_at=now,
                )
                session.add(row)
                session.flush()
                fix_id = row.id
            self._log(run_id, "surplus", f"{run_name(fix_id)} combines this work with newer work")
            log.info("run.fix_queued", parent=run_id, run=fix_id)
            self._live[fix_id] = _Live()
            self._publish_changed(fix_id)
            self._tasks[fix_id] = asyncio.create_task(self._drive(fix_id), name=f"run-{fix_id}")

    async def _fix_ended(self, run_id: int) -> None:
        """Finish the merge the user asked for, or say on the run why it needs them."""
        row = self.get(run_id)
        parents = [p for p in self._merge_ancestors(row) if p.state == S.AWAITING_FEEDBACK.value]
        if row.state in (S.PAUSED_BY_USER.value, S.BUDGET_EXHAUSTED.value) or self._closing:
            return  # it never started working: `advance_merges` tries again when it may
        error: str | None = None
        if row.state != S.AWAITING_FEEDBACK.value:
            error = f"The conflicts are not solved: {run_name(run_id)} {row.error or 'was cancelled'}"
        elif not row.head_sha:
            await self.discard(run_id)
            error = f"The conflicts are not solved: {run_name(run_id)} changed nothing. Its report says why."
        else:
            try:
                if why := await asyncio.to_thread(self._fix_problem, row, parents[0] if parents else None):
                    raise RunActionError(why)
                await self.merge(run_id)
            except (RunActionError, gitops.GitError) as exc:
                self._update(run_id, error=f"Combined with newer work, but not merged yet: {exc}")
                log.info("run.fix_needs_review", run=run_id, reason=str(exc))
        for p in parents:
            if self.get(p.id).state == S.AWAITING_FEEDBACK.value:
                self._update(p.id, resolution=None, error=error)
        if row.state == S.AWAITING_FEEDBACK.value:
            self._publish_reported(run_id)

    def _fix_problem(self, row: RunRow, parent: RunRow | None) -> str | None:
        """Why Surplus does not finish this merge by itself, or None when it may."""
        folder = self.projects.folder(row.project_id)
        if parent is None:
            return "the run it was made for no longer waits"
        if row.exit_reason != ExitReason.COMPLETED.value:
            return f"the agent was stopped early ({(row.exit_reason or '').replace('_', ' ')})"
        ref = f"refs/heads/{row.branch}"
        if not (parent.head_sha and row.base_sha and gitops.is_ancestor(folder, parent.head_sha, ref)):
            return "the result does not contain the approved work"
        marked, extra = gitops.merge_leftovers(folder, row.base_sha, parent.head_sha, ref)
        if marked:
            return f"conflicts are left in {', '.join(marked[:5])}"
        if row.verified_tests != "pass":
            return "its tests fail" if row.verified_tests == "fail" else "there are no tests to check it with"
        if extra:
            return f"the agent also changed {', '.join(extra[:5])}"
        if folder.resolve() == SOURCE_ROOT:
            return "this is Surplus's own code, which runs outside the sandbox, so look at it first"
        return None

    def _publish_reported(self, run_id: int) -> None:
        self.bus.publish(Event("run.reported", {"id": run_id, "project_id": self.get(run_id).project_id}))

    async def discard(self, run_id: int) -> RunRow:
        row = self.get(run_id)
        if row.state != S.AWAITING_FEEDBACK.value:
            raise RunActionError("only a run waiting for feedback can be discarded")
        if (fix := self.fix_of(run_id)) and fix.state != S.AWAITING_FEEDBACK.value:
            with contextlib.suppress(RunActionError):
                await self.cancel(fix.id)
        if row.branch:
            await asyncio.to_thread(gitops.delete_branch, self.projects.folder(row.project_id), row.branch)
        log.info("run.discarded", run=run_id, branch=row.branch)
        self._finish_feedback(run_id, "discarded")
        return self.get(run_id)

    def rate(self, run_id: int, rating: Rating | None) -> RunRow:
        """The user's 👍/👎 on a run that has ended; None takes it back. It never merges or discards.

        Its own event: `run.changed` on a failed run would send the "failed" alert to the phone again."""
        with self.sm.begin() as session:
            row = session.get(RunRow, run_id)
            if row is None:
                raise RunNotFoundError(run_id)
            if row.state in ACTIVE:
                raise RunActionError("a run can be rated once it has ended")
            row.rating = rating
            row.updated_at = self.clock.now()
            project_id = row.project_id
        log.info("run.rated", run=run_id, rating=rating)
        self.bus.publish(Event("run.rated", {"id": run_id, "project_id": project_id, "rating": rating}))
        return self.get(run_id)

    def mark_kept_going(self, run_id: int, at: datetime) -> None:
        """The user was seen working at `at` while this run went on (T-023). Only the first time counts, and
        not once the run was asked to stop."""
        live = self._live.get(run_id)
        if live is None or live.stop_reason is not None:
            return
        with self.sm.begin() as session:
            row = session.get(RunRow, run_id)
            if row is None or row.state != S.RUNNING.value or row.kept_going_at is not None:
                return
            row.kept_going_at = at
            row.updated_at = self.clock.now()
            project_id = row.project_id
        log.info("run.kept_going", run=run_id, at=at.isoformat())
        self.bus.publish(
            Event("run.changed", {"id": run_id, "project_id": project_id, "state": S.RUNNING.value})
        )

    def kept_going(self, since: datetime, limit: int = 5) -> list[RunRow]:
        """Runs that kept going while the user worked and still work, or ended after `since`; newest first."""
        with self.sm() as session:
            stmt = (
                select(RunRow)
                .where(
                    RunRow.kept_going_at.is_not(None),
                    or_(RunRow.state.in_([s.value for s in ACTIVE]), RunRow.ended_at >= since),
                )
                .order_by(RunRow.id.desc())
                .limit(limit)
            )
            rows = list(session.scalars(stmt))
            for r in rows:
                session.expunge(r)
        return rows

    def _finish_feedback(self, run_id: int, resolution: str) -> None:
        self._update(run_id, state=S.DONE, resolution=resolution)
        for name in ("repo", "media"):  # what was handed over is in the project by now
            shutil.rmtree(self.run_dir(run_id) / name, ignore_errors=True)

    async def recover(self) -> None:
        """At startup: runs that were active when Surplus stopped are marked interrupted; work is salvaged."""
        with self.sm() as session:
            stale = list(session.scalars(select(RunRow).where(RunRow.state.in_([s.value for s in ACTIVE]))))
            for r in stale:
                session.expunge(r)
        for row in stale:
            new_state = recover(RunState(row.state))
            if new_state is None:
                continue
            head = None
            clone = self.run_dir(row.id) / "repo"
            if row.branch and clone.is_dir():
                with contextlib.suppress(gitops.GitError, OSError, repo.UnsafePathError, KeyError):
                    # `update`: a continued run's branch is in the project already, and may only move forward.
                    head = await asyncio.to_thread(
                        gitops.fetch_branch, self.projects.folder(row.project_id), clone, row.branch, True
                    )
            if row.container:
                await self.runtime.remove(row.container)
            self._update(
                row.id,
                state=new_state,
                exit_reason=ExitReason.INTERRUPTED,
                error="Surplus stopped during this run"
                + (f"; branch {row.branch} was saved" if head else ""),
                head_sha=head,
                ended_at=self.clock.now(),
            )
            log.warning("run.recovered", run=row.id, previous=row.state, branch_saved=bool(head))
        # Containers left behind by runs that are not active any more.
        active = {s.value for s in ACTIVE}
        known = {self.container_name(r.id) for r in self.list_runs(limit=200) if r.state in active}
        for name in await self.runtime.list_run_containers(self.instance):
            if name not in known:
                await self.runtime.remove(name)

    async def shutdown(self) -> None:
        self._closing = True
        for task in list(self._tasks.values()):
            task.cancel()
        for task in list(self._tasks.values()):
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task

    # ------------------------------------------------------------------ internals: persistence + events

    def _update(self, run_id: int, state: RunState | None = None, **fields: Any) -> None:
        with self.sm.begin() as session:
            row = session.get(RunRow, run_id)
            assert row is not None
            if state is not None and state.value != row.state:
                transition(RunState(row.state), state)
                log.info("run.transition", run=run_id, frm=row.state, to=state.value, **_loggable(fields))
                row.state = state.value
            for key, value in fields.items():
                setattr(row, key, value.value if isinstance(value, ExitReason) else value)
            row.updated_at = self.clock.now()
        if state is not None:
            self._log(run_id, "surplus", f"state → {state.value}")
        self._publish_changed(run_id)

    def _publish_changed(self, run_id: int) -> None:
        row = self.get(run_id)
        self.bus.publish(
            Event("run.changed", {"id": run_id, "project_id": row.project_id, "state": row.state})
        )

    def _log(self, run_id: int, kind: str, text: str, is_error: bool = False) -> None:
        self._write_entry(run_id, LogEntry(self.clock.now(), kind, text, is_error))  # type: ignore[arg-type]

    def _write_entry(self, run_id: int, entry: LogEntry) -> None:
        live = self._live.get(run_id)
        if live is None:  # the run is over: go on counting, because the page skips a number it already has
            live = _Live(seq=max((e.get("seq", 0) for e in self.log_entries(run_id)), default=0))
        live.seq += 1
        data = {"seq": live.seq, **entry.to_json()}
        path = self.run_dir(run_id) / "log.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(data, ensure_ascii=False) + "\n")
        self.bus.publish(Event("run.log", {"id": run_id, "entry": data}))

    # ------------------------------------------------------------------ internals: the pipeline

    async def _drive(self, run_id: int) -> None:
        container: str | None = None
        try:
            container = await self._execute(run_id)
        except asyncio.CancelledError:
            row = self.get(run_id)
            if row.state in {s.value for s in ACTIVE}:
                self._update(
                    run_id, state=S.CANCELLED, exit_reason=ExitReason.USER_STOP, ended_at=self.clock.now()
                )
            container = row.container
            raise
        except PreflightError as exc:
            live = self._live.get(run_id)
            stopped = live is not None and live.stop_reason in GUARD_STOPS
            # The plan ran out before the container started (ADR 0024): not a failure, so it never trips the
            # circuit breaker.
            plan_stop = live is not None and live.stop_reason is ExitReason.BUDGET
            self._update(
                run_id,
                state=S.PAUSED_BY_USER
                if stopped
                else S.BUDGET_EXHAUSTED
                if plan_stop or any(p.startswith("limit:") for p in exc.problems)
                else S.FAILED,
                exit_reason=ExitReason.PREFLIGHT,
                error=str(exc),
                ended_at=self.clock.now(),
            )
        except Exception as exc:
            log.exception("run.failed", run=run_id)
            self._log(run_id, "error", f"internal error: {exc}", is_error=True)
            row = self.get(run_id)
            container = row.container
            if row.state in {s.value for s in ACTIVE}:
                self._update(
                    run_id,
                    state=S.FAILED,
                    exit_reason=ExitReason.INTERNAL_ERROR,
                    error=str(exc)[:2000],
                    ended_at=self.clock.now(),
                )
        finally:
            if container:
                with contextlib.suppress(Exception):
                    await asyncio.shield(self.runtime.remove(container))
            with contextlib.suppress(Exception):
                await asyncio.to_thread(self._ingest_run_logs, run_id)
            done = self._live.get(run_id)
            if done and done.saved and self.get(run_id).state == S.AWAITING_FEEDBACK.value:
                # Often 500 MB of installed packages: do not keep them while the run waits for you (ADR 0062).
                await asyncio.to_thread(shutil.rmtree, self.run_dir(run_id) / "repo", ignore_errors=True)
            self._tasks.pop(run_id, None)
            self._live.pop(run_id, None)
            row = self.get(run_id)
            if row.mode == MERGE_MODE:
                self._ending.add(run_id)
                try:
                    await self._fix_ended(run_id)
                except Exception:
                    log.exception("run.fix_end_failed", run=run_id)
                finally:
                    self._ending.discard(run_id)
            elif row.state == S.AWAITING_FEEDBACK.value:
                self._ending.add(run_id)
                try:
                    await self._auto_merge(run_id)
                except Exception:
                    log.exception("run.auto_merge_failed", run=run_id)
                finally:
                    self._ending.discard(run_id)
                    self._publish_reported(run_id)

    async def _execute(self, run_id: int) -> str | None:
        row = self.get(run_id)
        live = self._live[run_id]
        folder = self.projects.folder(row.project_id)
        rdir = self.run_dir(row.id)
        clone = rdir / "repo"
        cfg = rdir / "claude"

        # ---- preparing
        self._update(run_id, state=S.PREPARING)
        snap = self.projects.snapshot(row.project_id)
        if snap.backlog is None or snap.meta is None:
            raise PreflightError(["project files have errors"])
        fixing = row.mode == MERGE_MODE
        try:
            task = snap.backlog.get(row.task_id or "")
        except KeyError:
            if not fixing:
                raise
            task = BacklogItem(id=row.task_id or "T-000", title=row.task_title or "merge")
        token = self._token()
        claude_bin = self._claude_bin()
        if token is None or claude_bin is None:
            raise PreflightError(["token or CLI missing"])
        live.limits = Limits(
            row.cap_five_hour_pct if row.cap_five_hour_pct is not None else self.limits.max_five_hour_pct,
            row.cap_weekly_pct if row.cap_weekly_pct is not None else self.limits.max_weekly_pct,
        )
        resume = row.parent_run_id is not None and bool(row.session_id)
        state = await asyncio.to_thread(gitops.repo_state, folder)
        await asyncio.to_thread(gitops.snapshot_bundle, folder, rdir / "snapshot.bundle")
        if resume and row.branch and gitops.branch_exists(folder, row.branch):
            # Continuation: carry on from the parent's branch; diffs and commits count from the first base.
            branch = row.branch
            await asyncio.to_thread(gitops.prepare_clone, folder, clone, branch, True)
            base_sha = row.base_sha or ""
            update_branch = True
        elif fixing:
            parent = self.get(row.parent_run_id or 0)
            target = f"refs/heads/{row.base_branch}" if row.base_branch else "HEAD"
            start = (await asyncio.to_thread(gitops.git, folder, "rev-parse", target)).strip()
            branch = await asyncio.to_thread(gitops.unique_branch, folder, f"{parent.branch}-combined")
            base_sha = await asyncio.to_thread(gitops.prepare_clone, folder, clone, branch, False, start)
            message = f"Combine {parent.branch} with {row.base_branch or 'newer work'}"
            await asyncio.to_thread(gitops.begin_merge, clone, parent.head_sha or "", message)
            update_branch = False
        else:
            branch = await asyncio.to_thread(gitops.unique_branch, folder, prompt.branch_name(task))
            base_sha = await asyncio.to_thread(gitops.prepare_clone, folder, clone, branch)
            update_branch = False
        cfg.mkdir(parents=True, exist_ok=True)
        handed_over = rdir / "media"
        handed_over.mkdir(exist_ok=True)
        reference_files = await asyncio.to_thread(self._reference_files, run_id, folder, task.id)
        recent = _recent_runs(repo.ProjectFiles(folder).runs_dir)
        compose = partial(
            prompt.compose,
            name=snap.meta.name,
            description=snap.description_md,
            goals=snap.goals.goals,
            task=task,
            decisions=snap.decisions,
            recent_runs=recent,
            branch=branch,
            test_command=snap.meta.test_command,
            max_turns=row.max_turns,
            split=row.mode == "split",
            feedback_format=snap.meta.feedback_format,
            media_dir=prompt.MEDIA_DIR,
            references=reference_files,
            backlog=snap.backlog.items,
        )
        composed = compose()
        (rdir / "prompt.md").write_text(
            composed.prompt + "\n\n---\n\n" + composed.system_append, encoding="utf-8"
        )
        container = self.container_name(run_id)
        self._update(
            run_id,
            branch=branch,
            base_branch=row.base_branch if update_branch or fixing else state.branch,
            base_sha=base_sha,
            container=container,
        )
        if update_branch:
            self._log(run_id, "surplus", f"continuing {run_name(row.parent_run_id or 0)} on {branch}")
        else:
            self._log(
                run_id,
                "surplus",
                f"branch {branch} from {self.get(run_id).base_branch or 'detached HEAD'} @ {base_sha[:10]}",
            )
        await self.runtime.ensure_network()
        await self.runtime.ensure_proxy(self.settings.runner_image, self.settings.egress_allow)
        timeout_minutes = row.timeout_minutes or self.settings.run_timeout_minutes
        check_wanted = snap.meta.check_runs and row.mode == "work"
        check_minutes = CHECK_TIMEOUT_MINUTES + self.settings.test_timeout_minutes if check_wanted else 0
        lifetime = (timeout_minutes + self.settings.test_timeout_minutes + 15 + check_minutes) * 60
        await self.runtime.start(
            RunContainerSpec(
                name=container,
                run_id=run_name(run_id),
                instance=self.instance,
                image=self.settings.runner_image,
                workspace=clone,
                claude_config=cfg,
                media=handed_over,
                claude_bin=claude_bin,
                lifetime_seconds=lifetime,
                references=repo.ProjectFiles(folder).meta_dir / references.FOLDER
                if reference_files
                else None,
                memory=self.settings.run_memory,
                cpus=self.settings.run_cpus,
            )
        )
        if live.stop_reason is not None:
            raise PreflightError([f"stopped before start: {live.stop_detail or live.stop_reason.value}"])

        # ---- running
        before = {r.bucket: r for r in self.latest_readings()}
        self._update(run_id, state=S.RUNNING, started_at=self.clock.now())
        argv = [
            "claude",
            "-p",
            *(["--resume", row.session_id] if resume and row.session_id else []),
            "--output-format",
            "stream-json",
            "--verbose",
            "--model",
            row.model,
            *(["--effort", row.effort] if row.effort else []),
            "--max-turns",
            str(row.max_turns),
            "--permission-mode",
            "bypassPermissions",  # only ever inside the container (plan §9.2)
            "--strict-mcp-config",
            "--append-system-prompt",
            composed.system_append,
        ]
        user_prompt = composed.prompt
        if resume:
            parent = self.get(row.parent_run_id or 0)
            user_prompt = prompt.continuation_prompt(
                task, parent.exit_reason or "", live.limits.max_five_hour_pct, row.max_turns, reference_files
            )
        elif fixing:
            parent = self.get(row.parent_run_id or 0)
            _, conflicts = await asyncio.to_thread(
                gitops.merge_tree, folder, base_sha, parent.head_sha or "HEAD"
            )
            summary = json.loads(parent.report_json)["summary"] if parent.report_json else ""
            user_prompt = prompt.merge_prompt(
                task, row.base_branch or "HEAD", parent.branch or "", conflicts, summary, reference_files
            )
        if user_prompt != composed.prompt:
            (rdir / "prompt.md").write_text(
                user_prompt + "\n\n---\n\n" + composed.system_append, encoding="utf-8"
            )
        await self._run_agent(run_id, container, argv, user_prompt.encode("utf-8"), token, timeout_minutes)
        st = live.stream
        exit_reason = live.stop_reason or (
            ExitReason.MAX_TURNS
            if st.result_subtype == "error_max_turns"
            else ExitReason.AGENT_ERROR
            if (st.is_error or not st.finished)
            else ExitReason.COMPLETED
        )
        rise = reading_rise(st, FIVE_HOUR, before.get(FIVE_HOUR))
        spent = await asyncio.to_thread(self._spend, run_id, rise)

        # ---- wrapping up
        self._update(
            run_id,
            state=S.WRAPPING_UP,
            exit_reason=exit_reason,
            session_id=st.session_id,
            num_turns=st.num_turns,
            spent_pct_est=spent,
        )
        status = await self.runtime.exec(container, [*IN_CONTAINER_GIT, "status", "--porcelain"], timeout=120)
        if status.returncode == 0 and status.output.strip():
            await self.runtime.exec(container, [*IN_CONTAINER_GIT, "add", "--all"], timeout=300)
            await self.runtime.exec(
                container,
                [
                    *IN_CONTAINER_GIT,
                    "commit",
                    "--no-verify",
                    "--quiet",
                    "-m",
                    "chore(surplus): uncommitted work left by the agent",
                ],
                timeout=300,
            )
            self._log(run_id, "surplus", "committed changes the agent left uncommitted")
        try:
            head = await asyncio.to_thread(gitops.fetch_branch, folder, clone, branch, update_branch)
        except gitops.GitError as exc:
            # e.g. the agent deleted its clone's .git: nothing to bring back; the project is untouched.
            head = None
            self._log(run_id, "error", f"could not fetch {branch} from the run clone: {exc}", is_error=True)
        live.saved = head is not None
        commits = await asyncio.to_thread(gitops.commits_between, folder, base_sha, branch) if head else []
        files = await asyncio.to_thread(gitops.files_between, folder, base_sha, branch) if head else []
        if head == base_sha:
            commits, files = [], []
            await asyncio.to_thread(gitops.delete_branch, folder, branch)  # nothing to review
        self._update(run_id, head_sha=head if commits else None, commits=len(commits))
        self._log(run_id, "surplus", f"{len(commits)} commit(s) on {branch}; {len(files)} file(s) changed")

        # ---- verifying
        self._update(run_id, state=S.VERIFYING)
        verified = "none"
        test_out = ""
        if snap.meta.test_command:
            verified, test_out = await self._run_tests(run_id, container, snap.meta.test_command)
        self._update(run_id, verified_tests=verified)
        extraction = report.extract_report(st.final_text)
        rep, source = extraction.report, "agent"
        if rep is None and st.session_id and exit_reason is not ExitReason.BUDGET:
            self._log(run_id, "surplus", f"report invalid ({extraction.error}); asking once for a repair")
            rep = await self._repair(run_id, container, st.session_id, extraction.error or "", token)
            source = "repaired"
        if rep is None:
            rep, source = report.fallback_report(commits, files, verified), "fallback"
        check: report.Check | None = None
        if check_wanted and head and commits and exit_reason is ExitReason.COMPLETED:
            about = prompt.CheckInput(base_sha, verified, test_out, CHECK_MAX_TURNS)
            try:
                check, shown, verified, test_out = await self._check(
                    run_id, container, compose(check=about).prompt, snap.meta.test_command, head, about, token
                )
                rep = rep.model_copy(update={"media": [*rep.media, *shown]})
            except Exception as exc:  # the work itself is safe, so the run must not fail on its check
                log.exception("run.check_failed", run=run_id)
                check = _not_checked(f"it stopped on an error ({str(exc)[:300]})")
            total = await asyncio.to_thread(
                self._spend, run_id, reading_rise(live.stream, FIVE_HOUR, before.get(FIVE_HOUR)) or rise
            )
            if total is not None and spent is not None:
                check.spent_pct = max(0.0, total - spent)
            spent = total if total is not None else spent
            commits = await asyncio.to_thread(gitops.commits_between, folder, base_sha, branch)
            head = await asyncio.to_thread(gitops.git, folder, "rev-parse", f"refs/heads/{branch}")
            self._log(run_id, "surplus", f"check: {report.CHECK_LABELS[check.status]}: {check.summary}")
            log.info("run.checked", run=run_id, status=check.status, spent_pct=check.spent_pct)
            self._update(
                run_id,
                check_json=check.model_dump_json(),
                verified_tests=verified,
                spent_pct_est=spent,
                commits=len(commits),
                head_sha=head.strip(),
            )

        # ---- reporting
        self._update(run_id, state=S.REPORTING)
        rep = await asyncio.to_thread(self._collect_media, run_id, folder, rep)
        ended = self.clock.now()
        facts = report.RunFacts(
            run_id=run_name(run_id),
            project_id=row.project_id,
            task_id=task.id,
            task_title=task.title,
            model=row.model,
            branch=branch,
            started_at=self.get(run_id).started_at,
            ended_at=ended,
            state=S.AWAITING_FEEDBACK.value,
            exit_reason=exit_reason.value,
            verified_tests=verified,
            spent_pct_est=spent,
            commits=len(commits),
            report_source=source,  # type: ignore[arg-type]
        )
        report_path = await asyncio.to_thread(self._write_report, folder, row, facts, rep, test_out, check)
        limit = None if row.mode == "split" else prompt.MAX_SUGGESTIONS  # a split task needs all its parts
        await asyncio.to_thread(
            self._apply_to_backlog, row.project_id, task, rep, verified, bool(commits), limit
        )
        self._update(
            run_id,
            state=S.AWAITING_FEEDBACK,
            report_json=rep.model_dump_json(),
            report_source=source,
            report_path=str(report_path),
            ended_at=ended,
        )
        return container  # `_drive` reports it, once it is clear whether the user is needed

    async def _run_tests(self, run_id: int, container: str, command: str) -> tuple[str, str]:
        self._log(run_id, "surplus", f"running tests: {command}")
        res = await self.runtime.exec(
            container, ["sh", "-lc", command], timeout=self.settings.test_timeout_minutes * 60
        )
        verified = "pass" if res.returncode == 0 and not res.timed_out else "fail"
        test_out = res.output + ("\n[timed out]" if res.timed_out else "")
        (self.run_dir(run_id) / "tests.txt").write_text(test_out, encoding="utf-8")
        self._log(run_id, "surplus", f"tests {verified} (exit {res.returncode})", is_error=verified == "fail")
        return verified, test_out

    async def _check(
        self,
        run_id: int,
        container: str,
        question: str,
        test_command: str | None,
        head: str,
        about: prompt.CheckInput,
        token: str,
    ) -> tuple[report.Check, list[report.Media], str, str]:
        """A second agent, with no memory of the first, tries the finished work (ADR 0064). Its commits reach
        the project only when it finished properly and the tests did not get worse. Returns its findings, the
        files that show them, and the test result of the work as it is now."""
        live = self._live[run_id]
        row = self.get(run_id)
        verified, test_out = about.tests, about.test_output
        clean = [*IN_CONTAINER_GIT, "reset", "--hard", "--quiet"]
        await self.runtime.exec(container, clean, timeout=120)  # a test run may have changed tracked files
        argv = ["claude", "-p", "--output-format", "stream-json", "--verbose", "--model", CHECK_MODEL]
        argv += ["--max-turns", str(CHECK_MAX_TURNS), "--permission-mode", "bypassPermissions"]
        argv += ["--strict-mcp-config"]
        self._log(run_id, "surplus", f"checking the work with a new agent ({CHECK_MODEL})")
        live.stream, live.checking = StreamState(), True
        try:
            await self._run_agent(run_id, container, argv, question.encode(), token, CHECK_TIMEOUT_MINUTES)
        finally:
            live.checking = False
        st = live.stream
        if live.stop_reason is not None:
            return (
                _not_checked(f"it was stopped ({live.stop_detail or live.stop_reason.value})"),
                [],
                verified,
                test_out,
            )
        if st.result_subtype == "error_max_turns":
            return _not_checked("it used all its turns"), [], verified, test_out
        found, error = report.extract_check(st.final_text)
        if found is None or st.is_error:
            return (
                _not_checked(f"it gave no usable answer ({error or st.result_subtype})"),
                [],
                verified,
                test_out,
            )

        await self.runtime.exec(container, clean, timeout=120)
        ref = f"refs/heads/{row.branch}"
        now = await self.runtime.exec(container, [*IN_CONTAINER_GIT, "rev-parse", ref], timeout=60)
        if now.returncode != 0 or now.output.strip() == head:
            return (
                report.judge(found.model_copy(update={"fixed": []}), verified),
                found.media,
                verified,
                test_out,
            )
        after, after_out = (
            await self._run_tests(run_id, container, test_command) if test_command else (verified, test_out)
        )
        lost = "they made the tests fail" if after == "fail" and verified != "fail" else None
        if lost is None:
            folder, clone = self.projects.folder(row.project_id), self.run_dir(run_id) / "repo"
            try:
                await asyncio.to_thread(gitops.fetch_branch, folder, clone, row.branch or "", True)
                verified, test_out = after, after_out
            except gitops.GitError as exc:
                lost = f"they could not be saved ({exc})"
        if lost:
            problems = [*found.problems, f"The checker's own fixes were left out: {lost}."]
            found = found.model_copy(update={"fixed": [], "problems": problems})
            (self.run_dir(run_id) / "tests.txt").write_text(test_out, encoding="utf-8")
        return report.judge(found, verified), found.media, verified, test_out

    async def _run_agent(
        self,
        run_id: int,
        container: str,
        argv: list[str],
        stdin: bytes,
        token: str,
        timeout_minutes: int,
    ) -> None:
        live = self._live[run_id]
        limits = live.limits or self.limits
        stream = await self.runtime.exec_stream(container, argv, stdin, {TOKEN_ENV: token})
        timeout = timeout_minutes * 60

        async def watchdog() -> None:
            await asyncio.sleep(timeout)
            with contextlib.suppress(RunActionError):
                await self.stop(run_id, ExitReason.TIMEOUT, f"wall-clock limit of {timeout_minutes} min")
            await asyncio.sleep(self.settings.run_stop_grace_seconds)
            await self.runtime.remove(container)  # last resort: the CLI ignored the stop

        async def ingester() -> None:
            while True:
                await asyncio.sleep(INGEST_EVERY_SECONDS)
                await asyncio.to_thread(self._ingest_run_logs, run_id)

        guards = [asyncio.create_task(watchdog()), asyncio.create_task(ingester())]
        try:
            async for line in stream.lines():
                res = handle_line(live.stream, line, self.clock.now())
                for entry in res.entries:
                    self._write_entry(run_id, entry)
                if res.readings:
                    with self.sm.begin() as session:
                        insert_readings(session, res.readings)
                    self.bus.publish(Event("usage.updated", {"readings": len(res.readings)}))
                    reason = over_limit(res.readings, limits)
                    if reason and live.stop_reason is None:
                        await self.stop(run_id, ExitReason.BUDGET, reason)
            rc = await stream.wait()
            if rc != 0 and not live.stream.finished:
                self._log(
                    run_id, "error", f"CLI exited with {rc}: {stream.stderr_tail()[-1000:]}", is_error=True
                )
        finally:
            for g in guards:
                g.cancel()
            await asyncio.gather(*guards, return_exceptions=True)

    async def _repair(
        self, run_id: int, container: str, session_id: str, error: str, token: str
    ) -> report.RunReport | None:
        argv = [
            "claude",
            "-p",
            "--resume",
            session_id,
            "--output-format",
            "stream-json",
            "--verbose",
            "--model",
            "haiku",
            "--max-turns",
            "1",
            "--tools",
            "",
        ]
        state = StreamState()
        stream = await self.runtime.exec_stream(
            container, argv, report.repair_prompt(error).encode(), {TOKEN_ENV: token}
        )
        async for line in stream.lines():
            res = handle_line(state, line, self.clock.now())
            if res.readings:
                with self.sm.begin() as session:
                    insert_readings(session, res.readings)
        await stream.wait()
        extraction = report.extract_report(state.final_text)
        if extraction.report is None:
            self._log(
                run_id,
                "surplus",
                f"repair failed ({extraction.error}); using a fallback report",
                is_error=True,
            )
        return extraction.report

    def _reference_files(self, run_id: int, folder: Path, task_id: str) -> list[references.Reference]:
        """The reference files for this run (ADR 0059). One that cannot be used is named in the run's log and
        never fails the run."""
        try:
            found = references.listing(folder)
            if ":" in str(folder) and found.files:
                raise RefusedError("Podman cannot mount a folder with a colon in its path")
        except (RefusedError, OSError) as exc:
            log.warning("run.references_failed", run=run_id, reason=str(exc))
            self._log(run_id, "surplus", f"the agent does not get the reference files: {exc}", is_error=True)
            return []
        for u in found.unusable:
            if "/" not in u.path or u.path.startswith(f"{task_id}/"):
                self._log(
                    run_id, "surplus", f"reference file {u.path} is not used: {u.reason}", is_error=True
                )
        files = prompt.references_for(found.files, task_id)
        log.info("run.references", run=run_id, files=len(files))
        return files

    def _collect_media(self, run_id: int, folder: Path, rep: report.RunReport) -> report.RunReport:
        """Keep the files the report lists (ADR 0056). One that cannot be kept is logged, never an error."""
        listed = [*rep.media, *(m for q in rep.questions for m in q.media)]
        if not listed:
            return rep
        try:
            got = media.collect(
                self.run_dir(run_id) / "media", repo.ProjectFiles(folder).runs_dir, run_name(run_id), rep
            )
        except Exception as exc:
            log.exception("run.media_failed", run=run_id)
            self._log(run_id, "error", f"the files handed over could not be kept: {exc}", is_error=True)
            questions = [q.model_copy(update={"media": []}) for q in rep.questions]
            return rep.model_copy(update={"media": [], "questions": questions})
        for r in got.refused:
            log.warning("run.media_refused", run=run_id, file=r.file, reason=r.reason)
            self._log(run_id, "surplus", f"file not kept: {r.file or '(no name)'}: {r.reason}", is_error=True)
        if got.kept:
            log.info("run.media_kept", run=run_id, files=got.kept)
            self._log(run_id, "surplus", f"kept {len(got.kept)} file(s): {', '.join(got.kept)}")
        return got.report

    def media_file(self, run_id: int, name: str) -> Path | None:
        """A file this run handed over, by the name in its stored report."""
        runs_dir = repo.ProjectFiles(self.projects.folder(self.get(run_id).project_id)).runs_dir
        return media.stored_file(runs_dir, run_name(run_id), name)

    def _write_report(
        self,
        folder: Path,
        row: RunRow,
        facts: report.RunFacts,
        rep: report.RunReport,
        test_out: str,
        check: report.Check | None,
    ) -> Path:
        stamp = (facts.started_at or self.clock.now()).strftime("%Y-%m-%dT%H%MZ")
        path = repo.ProjectFiles(folder).runs_dir / f"{stamp}-{run_name(row.id)}.md"
        repo.atomic_write(path, report.render_run_md(facts, rep, test_out, check))
        return path

    def _apply_to_backlog(
        self,
        project_id: str,
        task: BacklogItem,
        rep: report.RunReport,
        verified: str,
        has_commits: bool,
        limit: int | None,
    ) -> None:
        """Tick the task off only if Surplus's own test run passed; add suggestions as `proposed` items."""

        def fn(doc: Backlog) -> None:
            if verified == "pass" and has_commits:
                with contextlib.suppress(KeyError):
                    doc.get(task.id).done = True
            _add_suggestions(doc, rep.next_suggestions, limit)

        try:
            self.projects.edit_backlog_latest(project_id, fn)
        except (repo.ConflictError, InvalidDocumentError, ValueError) as exc:
            log.warning("run.backlog_update_failed", project=project_id, task=task.id, error=str(exc))

    def _spend(self, run_id: int, rise: Rise | None) -> float | None:
        """Estimated spend in points of the 5-hour window, from the run's own tokens (ADR 0045)."""
        name = run_name(run_id)
        try:
            complete = self._ingest_run_logs(run_id)
        except Exception:
            log.exception("run.spend_ingest_failed", run=run_id)
            complete = False
        fit, own, others = None, [], []
        if complete:  # missing tokens would make the run look cheaper than it was
            with self.sm() as session:
                fit = latest_cost_model(session, FIVE_HOUR)
                own = run_usage(session, name)
                others = other_usage(session, name, rise.start, rise.end) if rise else []
        spend = run_spend(fit, own, others, rise.pct if rise else None)
        log.info(
            "run.spend_estimated",
            run=run_id,
            spent_pct=None if spend is None else round(spend.pct, 3),
            source=None if spend is None else spend.source.value,
            reading_rise=None if rise is None else rise.pct,
            low_confidence=None if fit is None else fit.low_confidence,
            events=len(own),
            other_events=len(others),
        )
        return None if spend is None else spend.pct

    def _ingest_run_logs(self, run_id: int) -> bool:
        """Store the run's new usage events; False if a log could not be read."""
        row = self.get(run_id)
        root = self.run_dir(run_id) / "claude" / "projects"
        if root.is_dir():
            stats = ingest_logs(
                self.sm,
                (root,),
                self.clock,
                UsageTag(run_id=run_name(run_id), project_id=row.project_id),
                source_name="agent_log",
            )
            return not stats.errors
        return True


def _not_checked(why: str) -> report.Check:
    return report.Check(status="not_checked", summary=f"The checker did not finish: {why}.")


def _recent_runs(runs_dir: Path) -> list[tuple[str, str]]:
    if not runs_dir.is_dir():
        return []
    files = sorted(runs_dir.glob("*.md"), reverse=True)[: prompt.MAX_RECENT_RUNS]
    return [(f.name, f.read_text(encoding="utf-8", errors="replace")) for f in files]


def _loggable(fields: dict[str, Any]) -> dict[str, Any]:
    keep = ("exit_reason", "branch", "head_sha", "commits", "verified_tests", "spent_pct_est", "error")
    out: dict[str, Any] = {}
    for k in keep:
        if k in fields:
            v = fields[k]
            out[k] = v.value if isinstance(v, ExitReason) else v
    return out
