"""What goes into the daily digest, read from the database (shared by Telegram and e-mail)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, tzinfo

import structlog

from surplus.clock import Clock
from surplus.collector.reset_watcher import project_reset
from surplus.collector.service import Collector
from surplus.inbox import Inbox
from surplus.notify import messages as msg
from surplus.planning import PlanService
from surplus.projects.service import ProjectService
from surplus.runner.service import RunService
from surplus.runner.state import RunState

log = structlog.get_logger(__name__)


def _aware(when: datetime) -> datetime:
    """SQLite gives naive datetimes back; they are UTC."""
    return when if when.tzinfo else when.replace(tzinfo=UTC)


def build(
    clock: Clock,
    tz: tzinfo,
    runs: RunService,
    collector: Collector,
    inbox: Inbox,
    projects: ProjectService,
    planner: PlanService | None,
) -> msg.DigestView:
    now = clock.now()
    since = now - timedelta(hours=24)
    rows = runs.list_runs(limit=200)
    recent = [r for r in rows if r.ended_at and _aware(r.ended_at) >= since]
    week = next((r for r in collector.latest() if r.bucket == "seven_day"), None)
    room: float | None = None
    if planner is not None:
        try:
            live = planner.current()
            room = live.plan.weekly.surplus if live.plan else None
        except Exception:  # the digest goes out without the plan rather than not at all
            log.exception("digest.plan_failed")
    return msg.DigestView(
        day=now.astimezone(tz),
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
        review=sum(r.state == RunState.AWAITING_FEEDBACK.value for r in rows),
        questions=len(inbox.pending()),
        proposed=len(projects.proposed()),
    )
