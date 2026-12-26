"""What every phone channel shows about a run, read from the database (shared by Telegram and ntfy)."""

from __future__ import annotations

import contextlib

from pydantic import ValidationError

from surplus.db.models import RunRow
from surplus.notify import messages as msg
from surplus.projects.service import ProjectService
from surplus.runner.report import RunReport
from surplus.runner.state import as_rating


def project_name(projects: ProjectService, project_id: str) -> str:
    """The project's display name, or its id when it has none (or is gone)."""
    try:
        snap = projects.snapshot(project_id)
    except Exception:
        return project_id
    return snap.meta.name if snap.meta else project_id


def run_view(projects: ProjectService, row: RunRow) -> tuple[msg.RunView, RunReport | None]:
    report: RunReport | None = None
    if row.report_json:
        with contextlib.suppress(ValidationError):
            report = RunReport.model_validate_json(row.report_json)
    # Why Surplus did not finish a merge by itself (ADR 0037) comes before what the run did.
    summary = "\n\n".join(x for x in (row.error, report.summary) if x) if report else None
    view = msg.RunView(
        run_id=row.id,
        project_name=project_name(projects, row.project_id),
        task_id=row.task_id,
        task_title=row.task_title,
        state=row.resolution or row.state if row.state == "done" else row.state,
        exit_reason=row.exit_reason,
        tests=row.verified_tests,
        spent_pct=row.spent_pct_est,
        commits=row.commits,
        trigger=row.trigger,
        rating=as_rating(row.rating),
        auto_merged=row.auto_merged and row.resolution == "merged",
        summary=summary,
        done=tuple(report.done) if report else (),
        not_done=tuple(report.not_done) if report else (),
        questions=len(report.questions) if report else 0,
    )
    return view, report
