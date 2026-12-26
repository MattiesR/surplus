"""How far a project is, in lines Claude can answer from (ADR 0041) — pure.

The project the conversation is about gets the full picture with every question: goals, tasks, runs with what
they reported, and what waits for the user. The wording keeps "an agent finished it" apart from "it is
merged", because only merged work is in the project.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, tzinfo

from surplus.db.models import RunRow
from surplus.projects.backlog import BacklogItem
from surplus.projects.repo import ProjectSnapshot
from surplus.runner.report import RunReport
from surplus.runner.state import ACTIVE, RunState

MAX_GOALS = 12
MAX_TASKS = 12
MAX_PROPOSED = 8
MAX_RUNS = 10
MAX_QUESTIONS = 8
MAX_NOT_DONE = 3
MAX_SUMMARY = 400
MAX_LINE = 200

_ACTIVE = frozenset(s.value for s in ACTIVE)


@dataclass(frozen=True)
class RunFact:
    id: int
    task_id: str | None
    title: str | None
    state: str
    outcome: str
    when: datetime
    tests: str | None = None
    commits: int = 0
    summary: str = ""
    not_done: tuple[str, ...] = ()


@dataclass(frozen=True)
class QuestionFact:
    ref: str  # "T-004 · r7 Q1"
    text: str


@dataclass(frozen=True)
class ProjectProgress:
    id: str
    name: str
    status: str
    goals: list[str] = field(default_factory=list)
    done: int = 0
    open: list[str] = field(default_factory=list)  # highest priority first
    proposed: list[str] = field(default_factory=list)
    runs: list[RunFact] = field(default_factory=list)  # newest first
    questions: list[QuestionFact] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


def clip(text: str, limit: int = MAX_LINE) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def outcome(state: str, resolution: str | None, exit_reason: str | None) -> str:
    """What became of a run, in the user's words."""
    if state == RunState.QUEUED.value:
        return "queued"
    if state in _ACTIVE:
        return "running now"
    if state == RunState.AWAITING_FEEDBACK.value:
        if resolution == "merging":
            return "being merged"
        early = f"; the agent stopped early: {exit_reason}" if exit_reason not in (None, "completed") else ""
        return f"waiting for the user's review, not merged yet{early}"
    if state == RunState.DONE.value:
        return resolution or "closed"
    return state.replace("_", " ") + (f" ({exit_reason})" if exit_reason and exit_reason != state else "")


def run_fact(row: RunRow, report: RunReport | None) -> RunFact:
    return RunFact(
        id=row.id,
        task_id=row.task_id,
        title=row.task_title,
        state=row.state,
        outcome=outcome(row.state, row.resolution, row.exit_reason),
        when=row.ended_at or row.started_at or row.created_at,
        tests=row.verified_tests,
        commits=row.commits,
        summary=report.summary if report else (row.error or ""),
        not_done=tuple(report.not_done) if report else (),
    )


def _after(item: BacklogItem) -> str:
    return f", after {', '.join(item.after)}" if item.after else ""


def project_progress(
    project_id: str, snap: ProjectSnapshot, runs: Sequence[RunFact], questions: Sequence[QuestionFact]
) -> ProjectProgress:
    items = snap.backlog.items if snap.backlog else []
    todo = sorted((i for i in items if not i.done and not i.proposed), key=lambda i: i.priority)  # stable
    return ProjectProgress(
        id=project_id,
        name=snap.meta.name if snap.meta else project_id,
        status=snap.meta.status.value if snap.meta else "error",
        goals=[f"{g.id}. {g.title}" for g in snap.goals.goals],
        done=sum(i.done for i in items),
        open=[
            f"{i.id} (P{i.priority}{', blocked' if 'blocked' in i.flags else ''}{_after(i)}) {i.title}"
            for i in todo
        ],
        proposed=[f"{i.id} {i.title}" for i in items if i.proposed and not i.done],
        runs=list(runs),
        questions=list(questions),
        errors=[f"{e.doc.value}.md: {e.message}" for e in snap.errors],
    )


def _listed(label: str, lines: Sequence[str], limit: int) -> list[str]:
    if not lines:
        return []
    out = [f"{label}:", *(f"  - {clip(t)}" for t in lines[:limit])]
    return [*out, f"  - … and {len(lines) - limit} more"] if len(lines) > limit else out


def _run_lines(r: RunFact, tz: tzinfo) -> list[str]:
    about = clip(" ".join(x for x in (r.task_id, r.title) if x) or "no task")
    facts = [r.when.astimezone(tz).strftime("%a %Y-%m-%d %H:%M"), r.outcome]
    if r.state not in _ACTIVE:
        facts += [f"{r.commits} commit{'' if r.commits == 1 else 's'}"]
        facts += [f"tests: {r.tests}"] if r.tests else []
    out = [f"  - r{r.id} · {' · '.join(facts)} · {about}"]
    if r.summary:
        out.append(f"    reported: {clip(r.summary, MAX_SUMMARY)}")
    if r.not_done:
        out.append("    not done: " + "; ".join(clip(t) for t in r.not_done[:MAX_NOT_DONE]))
    return out


def render_progress(p: ProjectProgress, tz: tzinfo) -> list[str]:
    """The lines of the project the conversation is about."""
    waiting = [r for r in p.runs if r.state == RunState.AWAITING_FEEDBACK.value]
    out = [
        f"This conversation is about project {p.id} “{p.name}” ({p.status}).",
        f"Tasks: {p.done} done · {len(p.open)} open · {len(p.proposed)} proposed by agents, not accepted yet",
    ]
    out += _listed("Goals", p.goals, MAX_GOALS) or ["Goals: none written yet"]
    out += _listed("Open tasks, highest priority first", p.open, MAX_TASKS)
    out += _listed("Proposed tasks", p.proposed, MAX_PROPOSED)
    if waiting:
        out.append("Waiting for the user's review: " + ", ".join(f"r{r.id}" for r in waiting))
    out += _listed(
        "Agents' questions waiting for the user", [f"{q.ref}: {q.text}" for q in p.questions], MAX_QUESTIONS
    )
    if p.runs:
        out.append("Latest runs, newest first:")
        for r in p.runs[:MAX_RUNS]:
            out += _run_lines(r, tz)
        if len(p.runs) > MAX_RUNS:
            out.append(f"  - … and {len(p.runs) - MAX_RUNS} older")
    else:
        out.append("Runs: none yet")
    out += _listed("Problems in its files", p.errors, MAX_LINE)
    return out
