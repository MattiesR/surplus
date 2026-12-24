"""Help chat API (ADR 0023): one streamed, read-only Claude Code turn per question.

`POST /api/chat` answers with NDJSON (one event per line, see `surplus.chat.stream`). The answer keeps
going when the request closes: `GET /api/chat/turns/{id}` replays and follows it, `…/stop` ends it (ADR 0035).
Proposals in the answer are applied by the UI through the normal project endpoints.
"""

from __future__ import annotations

import json
import uuid
from collections import Counter
from collections.abc import AsyncIterator, Callable, Sequence
from pathlib import Path
from typing import get_args

import structlog
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from surplus.api import control as control_api
from surplus.api import review as review_api
from surplus.chat.progress import (
    ProjectProgress,
    QuestionFact,
    RunFact,
    outcome,
    project_progress,
    run_fact,
)
from surplus.chat.prompt import (
    MAX_QUESTION_CHARS,
    BucketState,
    ChatContext,
    ProjectState,
    build_message,
    page_project,
    when,
)
from surplus.chat.service import ChatBusyError, ChatModel, ChatService, ChatTurn
from surplus.chat.source import folder_problem, source_folder
from surplus.collector.reset_watcher import project_reset
from surplus.db.models import ProjectRow, RunRow
from surplus.projects.repo import UnsafePathError
from surplus.projects.service import NotFoundError
from surplus.runner.report import RunReport

router = APIRouter(prefix="/api", tags=["chat"])
log = structlog.get_logger(__name__)
DEFAULT_MODEL: ChatModel = "sonnet"
PROJECT_RUNS = 50  # history read for the project a conversation is about


class ChatInfoOut(BaseModel):
    available: bool
    unavailable: str | None
    busy: bool
    models: list[str]
    default_model: str
    repo: str
    source_problems: dict[str, str] = Field(
        description="Project id → why the chat cannot read its source code; readable projects are left out"
    )


class ChatIn(BaseModel):
    message: str = Field(min_length=1, max_length=MAX_QUESTION_CHARS)
    model: ChatModel = DEFAULT_MODEL
    session_id: uuid.UUID | None = Field(default=None, description="continue this conversation")
    page: str = Field(default="/", max_length=300, pattern=r"^/[^\s]*$")
    project: str | None = Field(
        default=None,
        pattern=r"^([a-z0-9][a-z0-9_-]{0,99})?$",
        description="The project this question is about; empty = no project, null = the project of the page",
    )


def _chat(request: Request) -> ChatService:
    svc: ChatService = request.app.state.chat
    return svc


def _safe(lines: list[str], label: str, fn: Callable[[], list[str]]) -> None:
    """State is context, not a requirement: one failing part must not stop the chat."""
    try:
        lines.extend(fn())
    except Exception as exc:
        log.warning("chat.state_failed", part=label, error=str(exc))
        lines.append(f"{label}: unavailable")


def _run_fact(row: RunRow) -> RunFact:
    try:
        report = RunReport.model_validate_json(row.report_json) if row.report_json else None
    except ValueError:
        report = None  # an old or broken report: the run itself still counts
    return run_fact(row, report)


def build_progress(request: Request, project_id: str) -> ProjectProgress:
    st = request.app.state
    return project_progress(
        project_id,
        st.projects.snapshot(project_id),
        [_run_fact(r) for r in st.runs.list_runs(project_id, PROJECT_RUNS)],
        [QuestionFact(q.ref, q.text) for q in st.inbox.pending() if q.project_id == project_id],
    )


def _meta_dirs(rows: Sequence[ProjectRow]) -> list[Path]:
    """The `.surplus` folders every chat turn may read."""
    return [Path(r.path) / ".surplus" for r in rows if not r.missing]


def _source(request: Request, project_id: str, rows: Sequence[ProjectRow]) -> tuple[list[Path], str | None]:
    """The folder a question about this project adds to read its source code, or why it is refused (ADR 0049).

    The question itself and `GET /api/chat`, which explains the limits, both use this.
    """
    st = request.app.state
    present = {r.id: Path(r.path) for r in rows if not r.missing}
    folder = present.pop(project_id, None)
    if folder is None:
        return [], "that folder is missing"
    if folder.resolve().is_relative_to(_chat(request).repo.resolve()):
        return [], None  # the chat runs there
    try:
        return [source_folder(folder, present.values(), st.projects.home, st.projects.protected)], None
    except UnsafePathError as exc:
        return [], str(exc)


def _source_line(request: Request, project_id: str) -> tuple[str, list[Path]]:
    """The state line about the project's source code, and the folder to add if it is readable (ADR 0049)."""
    rows = request.app.state.registry.rows()
    folder = next((Path(r.path) for r in rows if r.id == project_id and not r.missing), None)
    if folder is None:
        return f"Source code of {project_id}: not readable, the project folder is missing", []
    if (problem := folder_problem(folder)) is not None:
        return f"Source code of {project_id}: not readable, {problem}", []
    added, refusal = _source(request, project_id, rows)
    if refusal is not None:
        log.warning("chat.source_refused", project=project_id, reason=refusal)
        return f"Source code of {project_id}: not readable, only its .surplus folder: {refusal}", []
    where = added[0] if added else folder
    return f"Source code of {project_id}: you can read it (read-only) in {where}", added


def _source_problems(request: Request) -> dict[str, str]:
    """Project id → why a question about that project cannot read its source code."""
    rows = request.app.state.registry.rows()
    meta_dirs = _meta_dirs(rows)
    problems: dict[str, str] = {}
    for r in rows:
        added, refusal = _source(request, r.id, rows)
        why = _chat(request).source_problem(Path(r.path), [*meta_dirs, *added], refusal)
        if why is not None:
            problems[r.id] = why
    return problems


def build_context(request: Request, page: str, project: str | None = None) -> tuple[ChatContext, list[Path]]:
    """What the question is sent with, and the folders its answer may read besides the Surplus repository."""
    st = request.app.state
    collector = st.collector
    now = collector.clock.now()
    lines: list[str] = []

    def split() -> list[str]:
        s = collector.week_split()
        if s is None:
            return []
        return [
            f"This week by source: you in Claude Code {s.manual:.0f}% · "
            f"chat and other apps {s.invisible:.0f}% · agents {s.agent:.0f}%"
        ]

    def control() -> list[str]:
        c = control_api._out(st.dispatcher)
        pause = (
            "paused until you resume"
            if c.paused_indefinitely
            else f"paused until {c.paused_until:%a %H:%M}"
            if c.paused and c.paused_until
            else "not paused"
        )
        return [
            f"Control: automatic runs {'on' if c.auto_enabled else 'off'} · {pause}"
            + (f" ({c.pause_reason})" if c.pause_reason else "")
            + f" · user active: {'yes' if c.user_active else 'no'}"
            + (f" ({c.activity_reason})" if c.activity_reason else ""),
            f"Dispatcher: {'could start a run now' if c.auto_start else 'no automatic run now'} · {c.reason}",
        ] + ([f"Circuit breaker paused: {', '.join(c.breaker_paused)}"] if c.breaker_paused else [])

    def prefs() -> list[str]:
        p = control_api._prefs(request)
        return [
            f"Preferences: working hours {p.working_hours_text or 'not set'} · "
            f"weekly target {p.weekly_target:.0f}%"
        ]

    def plan() -> list[str]:
        live = st.planner.current()
        p = live.plan
        if p is None:
            return [f"Plan: none ({live.unavailable})"]
        w = p.weekly
        conf = f" · confidence {live.confidence.value:.2f}" if live.confidence else ""
        out = [
            f"Plan: agents may use {p.allowed_now:.1f} pp of the current 5-hour window now"
            f"{f' ({p.blocked_now})' if p.blocked_now else ''}{conf} · week: "
            f"free {w.free:.1f} pp, your forecast need {w.manual_future:.1f}, reserve {w.reserve:.1f}, "
            f"surplus {w.surplus:.1f}, planned {p.planned_weekly:.1f}"
        ]
        out += [f"  why: {r}" for r in list(w.reasons)[:4]]
        for win in p.windows[:3]:
            out.append(
                f"  window {win.start:%a %H:%M}-{win.end:%H:%M}: your P90 {win.manual_p90:.0f} pp, "
                f"agents {win.allocation:.1f} of {win.capacity:.1f} pp ({win.reason})"
            )
        return out

    _safe(lines, "Week split", split)
    _safe(lines, "Control", control)
    _safe(lines, "Preferences", prefs)
    _safe(lines, "Plan", plan)

    buckets: list[BucketState] = []
    try:
        buckets = [
            BucketState(
                r.bucket,
                r.used_pct,
                None if r.resets_at is None else project_reset(r.resets_at, r.bucket, now),
            )
            for r in sorted(collector.latest(), key=lambda r: (r.bucket != "five_hour", r.bucket))
        ]
    except Exception as exc:
        log.warning("chat.state_failed", part="limits", error=str(exc))

    tz = st.settings.tz()
    running: Counter[str] = Counter()
    to_review: Counter[str] = Counter()
    questions: Counter[str] = Counter()
    latest: dict[str, RunRow] = {}

    def runs() -> list[str]:
        running.update(r.project_id for r in st.runs.active_runs())
        latest.update(st.runs.latest_per_project())
        return []

    def reviews() -> list[str]:
        to_review.update(r.project_id for r in review_api.get_review(request).runs)
        return []

    def inbox() -> list[str]:
        questions.update(q.project_id for q in st.inbox.pending())
        return []

    _safe(lines, "Runs per project", runs)
    _safe(lines, "Runs waiting for review per project", reviews)
    _safe(lines, "Open questions per project", inbox)

    def last_run(project_id: str) -> str:
        r = latest.get(project_id)
        if r is None:
            return ""
        ended = when(r.ended_at or r.started_at or r.created_at, tz)
        return f"r{r.id} {outcome(r.state, r.resolution, r.exit_reason)}, {ended}"

    projects: list[ProjectState] = []
    folders: list[Path] = []  # every project's .surplus, and the source of the one asked about
    try:
        counts = st.registry.task_counts()
        rows = st.registry.rows()
        folders = _meta_dirs(rows)
        for r in rows:
            meta = Path(r.path) / ".surplus"
            c = counts.get(r.id, {})
            projects.append(
                ProjectState(
                    r.id,
                    r.name,
                    r.status,
                    r.priority,
                    c.get("open", 0) + c.get("blocked", 0),
                    None if r.missing else str(meta),
                    tasks_done=c.get("done", 0),
                    tasks_proposed=c.get("proposed", 0),
                    running=running[r.id],
                    to_review=to_review[r.id],
                    questions=questions[r.id],
                    last_run=last_run(r.id),
                )
            )
    except Exception as exc:
        log.warning("chat.state_failed", part="projects", error=str(exc))

    focus: ProjectProgress | None = None
    if about := page_project(page) if project is None else project:
        try:
            focus = build_progress(request, about)
        except NotFoundError:
            lines.append(f"This conversation is about project {about}, which is not in Surplus any more.")
        except Exception as exc:
            log.warning("chat.state_failed", part="progress", error=str(exc))
            lines.append(f"This conversation is about project {about}; its progress is unavailable.")
        else:
            try:
                line, source = _source_line(request, about)
                lines.append(line)
                folders += source
            except Exception as exc:
                log.warning("chat.state_failed", part="source", error=str(exc))
                lines.append(f"Source code of {about}: not readable")

    return ChatContext(now, tz, page, buckets, lines, projects, focus), folders


@router.get("/chat")
def chat_info(request: Request) -> ChatInfoOut:
    svc = _chat(request)
    reason = svc.available
    return ChatInfoOut(
        available=reason is None,
        unavailable=reason,
        busy=svc.busy,
        models=list(get_args(ChatModel)),
        default_model=DEFAULT_MODEL,
        repo=str(svc.repo),
        source_problems=_source_problems(request),
    )


@router.post("/chat", response_class=StreamingResponse, responses={409: {}, 503: {}})
async def chat_turn(body: ChatIn, request: Request) -> StreamingResponse:
    """Ask one question. The answer streams as NDJSON events; the last one is `done` or `error`."""
    svc = _chat(request)
    if (reason := svc.available) is not None:
        raise HTTPException(503, reason)
    if svc.busy:
        raise HTTPException(409, "Claude is still answering the previous question")
    ctx, folders = build_context(request, body.page, body.project)
    try:
        turn = svc.start(build_message(body.message, ctx), body.model, body.session_id, folders)
    except ChatBusyError as exc:
        raise HTTPException(409, str(exc)) from None
    return _stream(turn)


def _stream(turn: ChatTurn) -> StreamingResponse:
    async def stream() -> AsyncIterator[bytes]:
        yield (json.dumps({"type": "turn", "turn_id": turn.id}) + "\n").encode()
        async for ev in turn.follow():
            yield (json.dumps(ev) + "\n").encode()

    return StreamingResponse(
        stream(), media_type="application/x-ndjson", headers={"Cache-Control": "no-cache"}
    )


def _turn(request: Request, turn_id: str) -> ChatTurn:
    turn = _chat(request).current
    if turn is None or turn.id != turn_id:
        raise HTTPException(404, "This answer is no longer available. Ask again.")
    return turn


@router.get("/chat/turns/{turn_id}", response_class=StreamingResponse)
async def follow_turn(turn_id: str, request: Request) -> StreamingResponse:
    """The running or last answer from its start, for a page that lost its connection."""
    return _stream(_turn(request, turn_id))


@router.post("/chat/turns/{turn_id}/stop", status_code=204)
async def stop_turn(turn_id: str, request: Request) -> None:
    _turn(request, turn_id)
    await _chat(request).stop()


@router.post("/chat/turns/{turn_id}/seen", status_code=204)
async def turn_seen(turn_id: str, request: Request) -> None:
    """A visible page showed the finished answer, so no notification is needed."""
    _turn(request, turn_id).seen = True
