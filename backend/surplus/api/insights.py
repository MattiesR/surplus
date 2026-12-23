"""Insights API (ADR 0043): agent work per project and week."""

from __future__ import annotations

from datetime import date
from typing import Annotated

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from surplus.collector.service import Collector
from surplus.config import Settings
from surplus.db.models import ProjectRow, RunRow
from surplus.insights import RunFacts, agent_work, report_weeks, week_start

router = APIRouter(prefix="/api", tags=["insights"])

DEFAULT_WEEKS = 8
MAX_WEEKS = 52


class WorkOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    runs: int = Field(description="Runs that started working: merged + discarded + open + helper + failed")
    merged: int
    discarded: int
    open: int = Field(description="Working, or waiting for your review")
    helper: int = Field(
        description="Part of another run's work: continued by it, or combining it with newer commits"
    )
    failed: int = Field(description="Failed, cancelled, or stopped before it had a result")
    spent_pct: float = Field(description="Estimated spend, in pp of the 5-hour window")
    unmeasured: int = Field(description="Runs that ended without a known spend; `spent_pct` misses them")
    merged_share: float | None = Field(description="merged / (merged + discarded), 0-1; null before either")
    spent_per_merged: float | None = Field(
        description="All spend, also of runs that were not merged, per merged run; null without a merged run"
    )


class ProjectWorkOut(BaseModel):
    project_id: str
    name: str | None = Field(description="null when the project is no longer in Surplus")
    total: WorkOut
    weeks: list[WorkOut] = Field(description="One per entry of the report's `weeks`")


class InsightsOut(BaseModel):
    weeks: list[date] = Field(description="Mondays (local time), oldest first; the last is this week")
    total: WorkOut
    by_week: list[WorkOut]
    projects: list[ProjectWorkOut] = Field(description="Projects with runs in these weeks, most spend first")


@router.get("/insights")
def get_insights(
    request: Request, weeks: Annotated[int, Query(ge=1, le=MAX_WEEKS)] = DEFAULT_WEEKS
) -> InsightsOut:
    """What agents did per project and calendar week. A run counts in the week it started in."""
    collector: Collector = request.app.state.collector
    settings: Settings = request.app.state.settings
    tz = settings.tz()
    mondays = report_weeks(collector.clock.now(), tz, weeks)
    stmt = select(
        RunRow.project_id,
        RunRow.started_at,
        RunRow.state,
        RunRow.resolution,
        RunRow.mode,
        RunRow.spent_pct_est,
    ).where(RunRow.started_at >= week_start(mondays[0], tz))
    with collector.sm() as session:
        runs = [
            RunFacts(project_id, started, state, resolution, mode, spent)
            for project_id, started, state, resolution, mode, spent in session.execute(stmt)
            if started is not None
        ]
        names = {pid: name for pid, name in session.execute(select(ProjectRow.id, ProjectRow.name))}
    data = agent_work(runs, mondays, tz)
    return InsightsOut(
        weeks=list(data.weeks),
        total=WorkOut.model_validate(data.total),
        by_week=[WorkOut.model_validate(w) for w in data.by_week],
        projects=[
            ProjectWorkOut(
                project_id=p.project_id,
                name=names.get(p.project_id),
                total=WorkOut.model_validate(p.total),
                weeks=[WorkOut.model_validate(w) for w in p.weeks],
            )
            for p in data.projects
        ],
    )
