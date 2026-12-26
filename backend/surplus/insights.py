"""Agent work per project and week, for the Insights page (ADR 0046) — pure.

Weeks are calendar weeks, Monday to Sunday in the user's timezone. A run belongs to the week it started in.
Spend is `run.spent_pct_est`: percentage points of the 5-hour window, not of the weekly limit.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta, tzinfo

from surplus.runner.state import ACTIVE, RunState

_ACTIVE = frozenset(s.value for s in ACTIVE)
_OPEN = _ACTIVE | {RunState.AWAITING_FEEDBACK.value}
_WEEK = timedelta(days=7)


@dataclass(frozen=True)
class RunFacts:
    project_id: str
    started_at: datetime
    state: str
    resolution: str | None
    mode: str
    spent_pct: float | None


@dataclass(frozen=True)
class Work:
    """What a group of runs came to. `runs` is the sum of the five outcomes below it."""

    runs: int = 0
    merged: int = 0
    discarded: int = 0
    open: int = 0  # working, or waiting for a review
    helper: int = 0  # part of another run's work: continued by it, or combining it with newer commits
    failed: int = 0  # failed, cancelled, or stopped before it had a result
    spent_pct: float = 0.0
    unmeasured: int = 0  # ended without a known spend, so `spent_pct` is too low

    @property
    def merged_share(self) -> float | None:
        """Merged runs among those the user decided on, 0-1."""
        decided = self.merged + self.discarded
        return self.merged / decided if decided else None

    @property
    def spent_per_merged(self) -> float | None:
        """Everything spent, also on discarded and failed runs, per merged run."""
        return self.spent_pct / self.merged if self.merged else None


@dataclass(frozen=True)
class ProjectWork:
    project_id: str
    total: Work
    weeks: tuple[Work, ...]  # one per week of the report


@dataclass(frozen=True)
class Insights:
    weeks: tuple[date, ...]  # Mondays, oldest first, without gaps; the last one is the current week
    total: Work
    by_week: tuple[Work, ...]
    projects: tuple[ProjectWork, ...]  # highest spend first


def week_of(ts: datetime, tz: tzinfo) -> date:
    """The Monday of the local calendar week `ts` is in."""
    day = ts.astimezone(tz).date()
    return day - timedelta(days=day.weekday())


def report_weeks(now: datetime, tz: tzinfo, count: int) -> tuple[date, ...]:
    current = week_of(now, tz)
    return tuple(current - _WEEK * i for i in reversed(range(count)))


def week_start(monday: date, tz: tzinfo) -> datetime:
    """Local midnight in UTC."""
    return datetime.combine(monday, time(), tz).astimezone(UTC)


def _outcome(run: RunFacts) -> str:
    # A merge run and the run it was made for are both "merged" in the end: count that work once.
    if run.mode == "merge" or run.resolution == "continued":
        return "helper"
    if run.state in _OPEN:
        return "open"
    if run.state == RunState.DONE.value and run.resolution in ("merged", "discarded"):
        return run.resolution
    if run.resolution == "undone":  # merged, and then taken out again
        return "discarded"
    return "failed"


def summarise(runs: Iterable[RunFacts]) -> Work:
    counts: dict[str, int] = defaultdict(int)
    spent = 0.0
    for run in runs:
        counts["runs"] += 1
        counts[_outcome(run)] += 1
        if run.spent_pct is not None:
            spent += run.spent_pct
        elif run.state not in _ACTIVE:
            counts["unmeasured"] += 1
    return Work(**counts, spent_pct=spent)


def agent_work(runs: Iterable[RunFacts], weeks: Sequence[date], tz: tzinfo) -> Insights:
    """Group `runs` by project and by week; runs outside `weeks` are left out."""
    cells: dict[tuple[str, date], list[RunFacts]] = defaultdict(list)
    for run in runs:
        if (week := week_of(run.started_at, tz)) in weeks:
            cells[run.project_id, week].append(run)
    projects = [
        ProjectWork(
            project_id=pid,
            total=summarise(r for w in weeks for r in cells.get((pid, w), ())),
            weeks=tuple(summarise(cells.get((pid, w), ())) for w in weeks),
        )
        for pid in {p for p, _ in cells}
    ]
    return Insights(
        weeks=tuple(weeks),
        total=summarise(r for rs in cells.values() for r in rs),
        by_week=tuple(summarise(r for (_, x), rs in cells.items() if x == w for r in rs) for w in weeks),
        projects=tuple(sorted(projects, key=lambda p: (-p.total.spent_pct, p.project_id))),
    )
