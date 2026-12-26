"""The Review page (ADR 0036): finished work, agents' suggestions, and what the user wants next."""

from __future__ import annotations

import json
from datetime import datetime, timedelta

import structlog
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from surplus import review
from surplus.db.models import RunRow
from surplus.projects import backlog as bl
from surplus.projects import repo
from surplus.projects.service import NotFoundError, ProjectService
from surplus.runner.report import Check, Media, RunReport
from surplus.runner.service import MERGING, RunService, can_continue, can_undo
from surplus.runner.state import Rating, RunState, as_rating

router = APIRouter(prefix="/api", tags=["review"])
log = structlog.get_logger(__name__)
MAX_RUNS = 500  # enough history for the reasons behind old suggestions


class IdeaOut(BaseModel):
    project_id: str
    task_id: str
    title: str
    size: str | None
    why: str = Field(description="The agent's reason, from its report; empty when unknown")
    run_id: int | None = Field(description="The run that suggested it")


class ReviewRunOut(BaseModel):
    id: int
    project_id: str
    project_name: str
    task_id: str | None
    task_title: str | None
    ended_at: datetime | None
    exit_reason: str | None
    tests: str | None
    check: Check | None = Field(description="What a second agent found when it tried the work")
    commits: int
    base_branch: str | None
    can_continue: bool
    rating: Rating | None = Field(description="What you thought of it")
    summary: str
    done: list[str]
    not_done: list[str]
    media: list[Media] = Field(description="Files for the run as a whole; a question's are in the Inbox")
    merging: bool = Field(description="You pressed Merge; an agent combines it with newer commits first")
    fix_run_id: int | None = Field(
        description="The run that is doing that now; empty while it waits its turn"
    )
    merge_waits: str | None = Field(description="Why no agent may combine it with newer work yet")
    merge_after: int | None = Field(description="The combined run to merge or discard before that starts")
    note: str | None = Field(description="Why it is not merged yet, after such an attempt")


class ReviewProjectOut(BaseModel):
    id: str
    name: str


class AutoMergedOut(BaseModel):
    id: int
    project_id: str
    project_name: str
    task_title: str | None
    summary: str
    ended_at: datetime | None


class ReviewOut(BaseModel):
    projects: list[ReviewProjectOut]
    runs: list[ReviewRunOut] = Field(description="Waiting for you to merge or discard; newest first")
    auto_merged: list[AutoMergedOut] = Field(
        description="Merged by Surplus itself in the last 7 days, and not undone"
    )
    ideas: list[IdeaOut] = Field(description="Tasks agents proposed that you have not accepted")


class ImproveIn(BaseModel):
    accept: list[str] = Field(default_factory=list, max_length=100, description="Proposed task ids to accept")
    text: str = Field(default="", max_length=4000, description="What you want, in your own words")
    run_id: int | None = Field(default=None, description="The run that `text` is about")


class ImproveOut(BaseModel):
    accepted: list[str]
    added: str | None


def _report(row: RunRow) -> RunReport | None:
    return RunReport.model_validate(json.loads(row.report_json)) if row.report_json else None


def _key(title: str) -> str:
    return " ".join(title.lower().split())


@router.get("/review")
def get_review(request: Request) -> ReviewOut:
    runs: RunService = request.app.state.runs
    projects: ProjectService = request.app.state.projects
    names = {r.id: r.name or r.id for r in request.app.state.registry.rows(include_missing=False)}
    reasons: dict[tuple[str, str], tuple[int, str]] = {}
    waiting: list[ReviewRunOut] = []
    auto_merged: list[AutoMergedOut] = []
    since = runs.clock.now() - timedelta(days=7)
    for row in runs.list_runs(limit=MAX_RUNS):
        rep = _report(row)
        for s in rep.next_suggestions if rep else []:
            reasons.setdefault((row.project_id, _key(s.title)), (row.id, s.why))
        if row.auto_merged and can_undo(row) and row.updated_at >= since:
            auto_merged.append(
                AutoMergedOut(
                    id=row.id,
                    project_id=row.project_id,
                    project_name=names.get(row.project_id, row.project_id),
                    task_title=row.task_title,
                    summary=rep.summary if rep else "",
                    ended_at=row.ended_at,
                )
            )
        if row.state != RunState.AWAITING_FEEDBACK.value:
            continue
        fix = runs.fix_of(row.id)
        if fix and fix.state == RunState.AWAITING_FEEDBACK.value:
            continue  # the combined run is listed instead
        waiting.append(
            ReviewRunOut(
                id=row.id,
                project_id=row.project_id,
                project_name=names.get(row.project_id, row.project_id),
                task_id=row.task_id,
                task_title=row.task_title,
                ended_at=row.ended_at,
                exit_reason=row.exit_reason,
                tests=row.verified_tests,
                check=Check.model_validate_json(row.check_json) if row.check_json else None,
                commits=row.commits,
                base_branch=row.base_branch,
                can_continue=can_continue(row),
                rating=as_rating(row.rating),
                summary=rep.summary if rep else (row.error or "This run has no report."),
                done=rep.done if rep else [],
                not_done=rep.not_done if rep else [],
                media=rep.media if rep else [],
                merging=row.resolution == MERGING,
                fix_run_id=fix.id if fix else None,
                merge_waits=runs.merge_waits.get(row.id),
                merge_after=runs.merge_after.get(row.id),
                note=row.error if rep else None,
            )
        )
    ideas = []
    for t in projects.proposed():
        run_id, why = reasons.get((t.project_id, _key(t.title)), (None, ""))
        ideas.append(
            IdeaOut(
                project_id=t.project_id, task_id=t.task_id, title=t.title, size=t.size, why=why, run_id=run_id
            )
        )
    return ReviewOut(
        projects=[ReviewProjectOut(id=i, name=n) for i, n in names.items()],
        runs=waiting,
        auto_merged=auto_merged,
        ideas=ideas,
    )


@router.post("/projects/{project_id}/improve")
def improve(project_id: str, body: ImproveIn, request: Request) -> ImproveOut:
    """Accept suggestions and add your own request, in one edit of backlog.md: all of it or nothing."""
    text = body.text.strip()
    if not body.accept and not text:
        raise HTTPException(422, "choose a suggestion or say what you want")
    run = None
    if body.run_id is not None:
        history = request.app.state.runs.list_runs(project_id, MAX_RUNS)
        run = next((r for r in history if r.id == body.run_id), None)
        if run is None:
            raise HTTPException(404, f"no run {body.run_id} in this project")
    out = ImproveOut(accepted=[], added=None)

    def edit(doc: bl.Backlog) -> None:
        out.accepted = [t for t in dict.fromkeys(body.accept) if review.accept(doc, t)]
        out.added = review.add_request(doc, text, run).id if text else None

    projects: ProjectService = request.app.state.projects
    try:
        projects.edit_backlog_latest(project_id, edit)
    except NotFoundError:
        raise HTTPException(404, f"no project {project_id}") from None
    except repo.ConflictError:
        raise HTTPException(409, "backlog.md is being changed right now; try again") from None
    except ValueError as exc:  # a suggestion that is gone, or a backlog.md that does not parse
        raise HTTPException(409, f"nothing was changed: {exc}") from None
    log.info("review.improve", project=project_id, run=body.run_id, accepted=out.accepted, added=out.added)
    return out
