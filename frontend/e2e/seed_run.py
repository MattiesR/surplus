"""Puts a finished run with a report in the e2e server's database: real runs need Podman. Prints its id.

It started ten weeks ago, so the Insights tests, which expect no recent runs, do not see it.
"""

import sys
from datetime import UTC, datetime, timedelta

from surplus.db.models import RunRow
from surplus.db.session import make_engine, make_sessionmaker

if __name__ == "__main__":
    db, project, report = sys.argv[1:]
    then = datetime.now(UTC) - timedelta(weeks=10)
    row = RunRow(
        project_id=project,
        task_id="T-001",
        task_title="Design the menu",
        state="awaiting_feedback",
        exit_reason="completed",
        model="haiku",
        max_turns=10,
        report_source="agent",
        report_json=report,
        created_at=then,
        started_at=then,
        ended_at=then,
        updated_at=then,
    )
    with make_sessionmaker(make_engine(f"sqlite:///{db}")).begin() as session:
        session.add(row)
        session.flush()
        print(row.id)
