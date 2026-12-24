"""Insights API: agent work per project and week (ADR 0046), and how full each week got (ADR 0049)."""

from __future__ import annotations

from datetime import date, datetime
from typing import Annotated

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from surplus.collector.service import Collector
from surplus.config import Settings
from surplus.db.models import ProjectRow, RunRow
from surplus.insights import RunFacts, agent_work, report_weeks, week_start
from surplus.utilisation import average_used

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


class WeekSplitOut(BaseModel):
    """In % of the weekly limit; adds up to the week's `used_pct`."""

    model_config = ConfigDict(from_attributes=True)

    manual: float = Field(description="You, in Claude Code")
    agent: float = Field(description="Surplus agents")
    invisible: float = Field(description="You, in chat and other apps")


class WeekUseOut(BaseModel):
    start: datetime
    end: datetime = Field(description="The weekly reset Claude reported; earlier if Claude moved it")
    current: bool
    used_pct: float = Field(description="Highest reading of the week, in % of the weekly limit")
    last_reading_at: datetime
    may_be_higher: bool = Field(description="The last reading was more than 5 hours before the week ended")
    split: WeekSplitOut | None = Field(description="null when who used it was never measured")


class UtilisationOut(BaseModel):
    weeks: list[WeekUseOut] = Field(description="Oldest first; weeks without a reading are left out")
    average_used_pct: float | None = Field(description="Mean of the finished weeks; null before the first")


@router.get("/insights/utilisation")
def get_utilisation(
    request: Request, weeks: Annotated[int, Query(ge=1, le=MAX_WEEKS)] = DEFAULT_WEEKS
) -> UtilisationOut:
    """How much of the weekly limit was used, from one weekly reset to the next, and by whom."""
    collector: Collector = request.app.state.collector
    history = collector.utilisation_history(weeks)
    return UtilisationOut(
        weeks=[
            WeekUseOut(
                start=week.start,
                end=week.end,
                current=week.current,
                used_pct=week.used_pct,
                last_reading_at=week.last_reading_at,
                may_be_higher=week.may_be_higher,
                split=None if split is None else WeekSplitOut.model_validate(split),
            )
            for week, split in history
        ],
        average_used_pct=average_used([week for week, _ in history]),
    )
