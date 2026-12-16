"""Help chat API (ADR 0023): one streamed, read-only Claude Code turn per question.

`POST /api/chat` answers with NDJSON (one event per line, see `surplus.chat.stream`). Closing the request
stops the CLI. Proposals in the answer are applied by the UI through the normal project endpoints.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import get_args

import structlog
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from surplus.api import control as control_api
from surplus.chat.prompt import (
    MAX_QUESTION_CHARS,
    BucketState,
    ChatContext,
    ProjectState,
    build_message,
)
from surplus.chat.service import ChatBusyError, ChatModel, ChatService
from surplus.collector.reset_watcher import project_reset

router = APIRouter(prefix="/api", tags=["chat"])
log = structlog.get_logger(__name__)
DEFAULT_MODEL: ChatModel = "sonnet"


class ChatInfoOut(BaseModel):
    available: bool
    unavailable: str | None
    busy: bool
    models: list[str]
    default_model: str
    repo: str


class ChatIn(BaseModel):
    message: str = Field(min_length=1, max_length=MAX_QUESTION_CHARS)
    model: ChatModel = DEFAULT_MODEL
    session_id: uuid.UUID | None = Field(default=None, description="continue this conversation")
    page: str = Field(default="/", max_length=300, pattern=r"^/[^\s]*$")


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


def build_context(request: Request, page: str) -> tuple[ChatContext, list[Path]]:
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
            f"Plan: agents may use {p.allowed_now:.1f} pp of the current 5-hour window{conf} · week: "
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

    projects: list[ProjectState] = []
    meta_dirs: list[Path] = []
    try:
        counts = st.registry.task_counts()
        for r in st.registry.rows():
            meta = Path(r.path) / ".surplus"
            if not r.missing:
                meta_dirs.append(meta)
            c = counts.get(r.id, {})
            projects.append(
                ProjectState(
                    r.id,
                    r.name,
                    r.status,
                    r.priority,
                    c.get("open", 0) + c.get("blocked", 0),
                    None if r.missing else str(meta),
                )
            )
    except Exception as exc:
        log.warning("chat.state_failed", part="projects", error=str(exc))

    tz = st.settings.tz()
    return ChatContext(now, tz, page, buckets, lines, projects), meta_dirs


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
    )


@router.post("/chat", response_class=StreamingResponse, responses={409: {}, 503: {}})
async def chat_turn(body: ChatIn, request: Request) -> StreamingResponse:
    """Ask one question. The answer streams as NDJSON events; the last one is `done` or `error`."""
    svc = _chat(request)
    if (reason := svc.available) is not None:
        raise HTTPException(503, reason)
    if svc.busy:
        raise HTTPException(409, "Claude is still answering the previous question")
    ctx, meta_dirs = build_context(request, body.page)
    message = build_message(body.message, ctx)

    async def stream() -> AsyncIterator[bytes]:
        try:
            async for ev in svc.turn(message, body.model, body.session_id, meta_dirs):
                yield (json.dumps(ev) + "\n").encode()
        except ChatBusyError as exc:
            yield (json.dumps({"type": "error", "message": str(exc)}) + "\n").encode()

    return StreamingResponse(
        stream(), media_type="application/x-ndjson", headers={"Cache-Control": "no-cache"}
    )
