"""Agent work per project and week (ADR 0046): the pure grouping and GET /api/insights."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from surplus.api.app import create_app
from surplus.api.auth import load_or_create_token
from surplus.clock import FakeClock
from surplus.config import Paths, Settings
from surplus.db.models import ProjectRow, RunRow
from surplus.insights import RunFacts, agent_work, report_weeks, summarise, week_of, week_start

from conftest import T0

BASE = "http://127.0.0.1:8765"
AMS = ZoneInfo("Europe/Amsterdam")
THIS_WEEK = date(2026, 11, 23)  # T0 is Wednesday 2026-11-25


def run(
    project: str = "a",
    started: datetime = T0,
    state: str = "done",
    resolution: str | None = "merged",
    mode: str = "work",
    spent: float | None = 5.0,
) -> RunFacts:
    return RunFacts(project, started, state, resolution, mode, spent)


def test_weeks_start_on_monday_in_local_time() -> None:
    sunday_utc = datetime(2026, 11, 22, 23, 30, tzinfo=UTC)
    assert week_of(sunday_utc, UTC) == date(2026, 11, 16)
    assert week_of(sunday_utc, AMS) == THIS_WEEK  # already Monday 00:30 there
    assert week_start(THIS_WEEK, AMS) == datetime(2026, 11, 22, 23, 0, tzinfo=UTC)


def test_report_weeks_have_no_gaps_across_a_clock_change() -> None:
    now = datetime(2026, 11, 2, 12, 0, tzinfo=UTC)  # the clocks went back on 2026-10-25
    assert report_weeks(now, AMS, 3) == (date(2026, 10, 19), date(2026, 10, 26), date(2026, 11, 2))
    assert week_start(date(2026, 10, 19), AMS).hour == 22
    assert week_start(date(2026, 10, 26), AMS).hour == 23


def test_every_run_has_one_outcome() -> None:
    work = summarise(
        [
            run(),
            run(resolution="discarded"),
            run(state="awaiting_feedback", resolution=None),
            run(state="awaiting_feedback", resolution="merging"),
            run(state="running", resolution=None, spent=None),
            run(resolution="continued"),
            run(mode="merge"),
            run(state="failed", resolution=None, spent=None),
            run(state="cancelled", resolution=None),
        ]
    )
    assert (work.merged, work.discarded, work.open, work.helper, work.failed) == (1, 1, 3, 2, 2)
    assert work.runs == 9
    assert work.unmeasured == 1  # the failed run; the running one is not finished yet
    assert work.merged_share == 0.5


def test_spend_per_merged_run_includes_what_led_to_it() -> None:
    # A run that hit its cap, its merged continuation, a merge run for it, and a discarded run: one result.
    work = summarise(
        [
            run(resolution="continued", spent=10),
            run(spent=6),
            run(mode="merge", spent=2),
            run(resolution="discarded", spent=4),
        ]
    )
    assert work.merged == 1
    assert work.spent_per_merged == pytest.approx(22)


def test_shares_are_unknown_before_any_decision() -> None:
    work = summarise([run(state="awaiting_feedback", resolution=None)])
    assert work.merged_share is None
    assert work.spent_per_merged is None


def test_groups_by_project_and_week() -> None:
    weeks = report_weeks(T0, UTC, 2)
    data = agent_work(
        [
            run("a", spent=3),
            run("b", spent=9),
            run("b", T0 - timedelta(days=7), resolution="discarded", spent=1),
            run("c", T0 - timedelta(days=21)),  # before the report
        ],
        weeks,
        UTC,
    )
    assert [p.project_id for p in data.projects] == ["b", "a"]  # most spend first
    b, a = data.projects
    assert [w.spent_pct for w in b.weeks] == [1, 9]
    assert [w.runs for w in a.weeks] == [0, 1]
    assert [w.spent_pct for w in data.by_week] == [1, 12]
    assert (data.total.runs, data.total.spent_pct) == (3, 13)


@pytest.fixture
def client(paths: Paths, clock: FakeClock) -> Iterator[TestClient]:
    app = create_app(paths, Settings(timezone="Europe/Amsterdam"), clock, background=False)
    with TestClient(app, base_url=BASE) as c:
        token = load_or_create_token(paths.api_token_file)
        assert c.get(f"/auth?token={token}", follow_redirects=False).status_code == 303
        yield c


def add_run(sm: sessionmaker[Session], project: str, started: datetime | None, **values: object) -> None:
    fields = {"state": "done", "resolution": "merged", "spent_pct_est": 5.0, **values}
    with sm.begin() as s:
        s.add(
            RunRow(
                project_id=project,
                model="opus",
                max_turns=50,
                created_at=started or T0,
                started_at=started,
                updated_at=T0,
                **fields,
            )
        )


def test_api_requires_auth(paths: Paths, clock: FakeClock) -> None:
    with TestClient(create_app(paths, Settings(), clock, background=False), base_url=BASE) as c:
        assert c.get("/api/insights").status_code == 401


def test_api_without_runs(client: TestClient) -> None:
    body = client.get("/api/insights").json()
    assert len(body["weeks"]) == 8
    assert body["weeks"][-1] == THIS_WEEK.isoformat()
    assert body["projects"] == []
    assert body["total"]["runs"] == 0


def test_api_reports_projects_and_weeks(client: TestClient, sm: sessionmaker[Session]) -> None:
    with sm.begin() as s:
        s.add(
            ProjectRow(
                id="here",
                path="/p/here",
                name="Still Here",
                status="active",
                priority=1,
                content_hash="x",
                indexed_at=T0,
            )
        )
    add_run(sm, "here", T0)
    add_run(sm, "here", T0, resolution="discarded", spent_pct_est=3.0)
    add_run(sm, "gone", datetime(2026, 11, 15, 23, 0, tzinfo=UTC))  # exactly the first local midnight
    add_run(sm, "gone", datetime(2026, 11, 15, 22, 59, tzinfo=UTC))  # just before it
    add_run(sm, "here", None, state="cancelled", resolution=None)  # never started working

    body = client.get("/api/insights?weeks=2").json()
    assert body["weeks"] == ["2026-11-16", "2026-11-23"]
    here, gone = body["projects"]
    assert (here["project_id"], here["name"]) == ("here", "Still Here")
    assert here["total"]["runs"] == 2
    assert here["total"]["merged_share"] == 0.5
    assert here["total"]["spent_per_merged"] == 8.0
    assert (gone["project_id"], gone["name"]) == ("gone", None)
    assert [w["runs"] for w in gone["weeks"]] == [1, 0]
    assert [w["runs"] for w in body["by_week"]] == [1, 2]


@pytest.mark.parametrize("weeks", [0, 53])
def test_api_limits_the_range(client: TestClient, weeks: int) -> None:
    assert client.get(f"/api/insights?weeks={weeks}").status_code == 422
