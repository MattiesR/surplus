# ruff: noqa: F811 - the run fixtures (`env`) are imported from test_runner_service
"""The Review page's API (ADR 0036): finished work, suggestions with their reasons, and improvements."""

from __future__ import annotations

from collections.abc import Callable, Iterator

import pytest
from alembic import command
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from test_runner_service import Env, env, git_identity, hello_agent, run_to_end  # noqa: F401 - fixtures

from surplus.api.app import create_app
from surplus.api.auth import CSRF_COOKIE, CSRF_HEADER, load_or_create_token
from surplus.config import Paths, Settings
from surplus.db.models import RunRow
from surplus.db.session import alembic_config, make_engine, make_sessionmaker
from surplus.projects import backlog as bl


@pytest.fixture
def client_for(env: Env, paths: Paths) -> Iterator[Callable[[], TestClient]]:
    opened: list[TestClient] = []

    def make() -> TestClient:
        p = Paths(paths.data_dir, paths.config_dir, paths.claude_dir, projects_root=env.folder.parent)
        c = TestClient(
            create_app(p, Settings(), env.clock, background=False), base_url="http://127.0.0.1:8765"
        )
        c.__enter__()
        opened.append(c)
        c.get(f"/auth?token={load_or_create_token(p.api_token_file)}", follow_redirects=False)
        c.headers[CSRF_HEADER] = c.cookies[CSRF_COOKIE]
        return c

    yield make
    for c in opened:
        c.__exit__(None, None, None)


def backlog(e: Env) -> bl.Backlog:
    return bl.parse((e.folder / ".surplus/backlog.md").read_text())


async def test_review_and_improve(env: Env, client_for: Callable[[], TestClient]) -> None:
    env.runtime.agents.append(hello_agent())
    run = await run_to_end(env)
    c = client_for()
    got = c.get("/api/review").json()
    [r] = got["runs"]
    assert (r["id"], r["project_id"], r["tests"], r["commits"]) == (run.id, "demo", "pass", 1)
    assert r["summary"] and got["projects"][0]["id"] == "demo"
    [idea] = got["ideas"]
    assert (idea["task_id"], idea["title"], idea["run_id"]) == ("T-002", "Add a goodbye file", run.id)
    assert idea["why"]

    url = "/api/projects/demo/improve"
    before = backlog(env).render()
    # One unknown suggestion: nothing at all changes, so nothing is added twice on a retry.
    bad = c.post(url, json={"accept": ["T-002", "T-999"], "text": "x"})
    assert bad.status_code == 409 and backlog(env).render() == before
    assert c.post(url, json={"text": "  "}).status_code == 422
    assert c.post(url, json={"text": "x", "run_id": 99}).status_code == 404
    assert c.post("/api/projects/nope/improve", json={"text": "x"}).status_code == 404

    said = "Say it louder — acceptance: with\nthree exclamation marks"
    ok = c.post(url, json={"accept": ["T-002", "T-002"], "text": said, "run_id": run.id})
    assert ok.json() == {"accepted": ["T-002"], "added": "T-003"}, ok.text
    doc = backlog(env)
    assert not doc.get("T-002").proposed
    mine = doc.get("T-003")
    assert mine.title.startswith("Revise r1 (T-001): Say it louder") and mine.priority == 1
    assert "three exclamation marks" in (mine.acceptance or "") and not mine.proposed
    assert c.get("/api/review").json()["ideas"] == []

    # Accepted meanwhile: fine. A long spoken idea without a run keeps its text.
    long = "word " * 150
    ok = c.post(url, json={"accept": ["T-002"], "text": long})
    assert ok.json() == {"accepted": [], "added": "T-004"}
    idea4 = backlog(env).get("T-004")
    assert len(idea4.title) <= 160 and idea4.acceptance == long.strip()


async def test_rate_a_run(env: Env, client_for: Callable[[], TestClient]) -> None:
    env.runtime.agents.append(hello_agent())
    run = await run_to_end(env)
    c = client_for()
    url = f"/api/runs/{run.id}/rating"
    assert c.get(f"/api/runs/{run.id}").json()["rating"] is None

    ok = c.put(url, json={"rating": "good"})
    assert (ok.status_code, ok.json()["rating"], ok.json()["state"]) == (200, "good", "awaiting_feedback")
    assert [r["rating"] for r in c.get("/api/runs?project_id=demo").json()] == ["good"]
    assert c.get("/api/review").json()["runs"][0]["rating"] == "good"
    assert c.put(url, json={"rating": None}).json()["rating"] is None

    for bad in ({"rating": "great"}, {}):
        assert c.put(url, json=bad).status_code == 422
    assert c.put("/api/runs/99/rating", json={"rating": "bad"}).status_code == 404
    with env.sm.begin() as s:
        row = s.get(RunRow, run.id)
        assert row is not None
        row.state = "running"
    refused = c.put(url, json={"rating": "bad"})
    assert refused.status_code == 409 and "ended" in refused.json()["detail"]


async def test_rating_a_failed_run_does_not_report_the_failure_again(env: Env) -> None:
    env.runtime.agents.append(hello_agent())
    run = await run_to_end(env)
    with env.sm.begin() as s:
        row = s.get(RunRow, run.id)
        assert row is not None
        row.state = "failed"
    async with env.bus.subscribe() as events:
        env.svc.rate(run.id, "bad")
        event = events.get_nowait()
        assert (event.type, event.data["rating"]) == ("run.rated", "bad") and events.empty()


def test_migration_keeps_old_runs_unrated(paths: Paths) -> None:
    cfg = alembic_config(paths.db_url)
    command.upgrade(cfg, "0009")
    engine = make_engine(paths.db_url)
    with engine.begin() as db:
        db.execute(
            text(
                "INSERT INTO run (project_id, state, model, max_turns, commits, base_dirty, trigger, mode,"
                " created_at, updated_at) VALUES ('demo', 'done', 'opus', 10, 1, 0, 'manual', 'work',"
                " '2026-12-01 10:00:00', '2026-12-01 10:00:00')"
            )
        )
    command.upgrade(cfg, "head")
    with make_sessionmaker(engine)() as s:
        [row] = s.scalars(select(RunRow))
        assert (row.project_id, row.rating) == ("demo", None)
    command.downgrade(cfg, "0009")
    with engine.connect() as db:
        assert "rating" not in [c[1] for c in db.execute(text("PRAGMA table_info(run)"))]
    engine.dispose()


async def test_what_merged_by_itself_can_be_undone(env: Env, client_for: Callable[[], TestClient]) -> None:
    env.runtime.agents.append(hello_agent())
    run = await run_to_end(env)
    c = client_for()
    undo = f"/api/runs/{run.id}/undo"
    assert c.post(undo).status_code == 409  # not merged yet
    await env.svc.merge(run.id)
    assert c.get(f"/api/runs/{run.id}").json()["can_undo"] is True
    assert c.get("/api/review").json()["auto_merged"] == []  # the user did this one
    env.svc._update(run.id, auto_merged=True)
    assert [r["id"] for r in c.get("/api/review").json()["auto_merged"]] == [run.id]
    done = c.post(undo).json()
    assert (done["resolution"], done["can_undo"]) == ("undone", False)
    assert c.get("/api/review").json()["auto_merged"] == [] and c.post(undo).status_code == 409
    assert c.post("/api/runs/99/undo").status_code == 404
