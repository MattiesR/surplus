# ruff: noqa: F811 - the run fixtures (`env`) are imported from test_runner_service
"""Old files that runs handed over are deleted, and nothing else (ADR 0058)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from test_media import PNG, QUESTION, media_agent
from test_review import client_for  # noqa: F401 - fixture
from test_runner_service import Env, env, git_identity, run_to_end  # noqa: F401 - fixtures

from surplus.cleanup import EVERY, KEEP, KEEP_CLONE, KEEP_PACKAGES, MediaCleanup
from surplus.db.models import RunRow
from surplus.inbox import Inbox
from surplus.projects import repo
from surplus.runner.state import RunState


def cleanup(e: Env) -> MediaCleanup:
    return MediaCleanup(e.clock, e.svc, Inbox(e.sm, e.clock, e.bus, e.projects), e.projects.registry)


def kept(e: Env, run_id: int) -> Path:
    return e.folder / f".surplus/runs/media/r{run_id}"


async def handed_over(e: Env, ask: bool = False) -> RunRow:
    report = {"questions": [QUESTION]} if ask else {"questions": [], "media": [{"file": "a.png"}]}
    e.runtime.agents.append(media_agent({"a.png": PNG}, **report))
    run = await run_to_end(e)
    assert (kept(e, run.id) / "a.png").read_bytes() == PNG
    return run


def set_state(e: Env, run_id: int, state: RunState) -> None:
    with e.sm.begin() as s:
        row = s.get(RunRow, run_id)
        assert row is not None
        row.state = state.value


async def test_files_go_after_the_keep_time_and_the_report_stays(
    env: Env, client_for: Callable[[], TestClient]
) -> None:
    run = await handed_over(env)
    await env.svc.merge(run.id)
    env.clock.advance(KEEP - timedelta(minutes=1))
    assert cleanup(env).clean() == [] and kept(env, run.id).is_dir()
    env.clock.advance(timedelta(minutes=1))
    assert cleanup(env).clean() == [run.id]
    assert not kept(env, run.id).exists() and (kept(env, run.id).parent / ".gitignore").exists()
    assert cleanup(env).clean() == []

    assert run.report_path is not None and Path(run.report_path).is_file()
    c = client_for()
    assert c.get(f"/api/runs/{run.id}").json()["report"]["media"][0]["file"] == "a.png"
    gone = c.get(f"/api/runs/{run.id}/media/a.png")
    assert gone.status_code == 404 and "deleted after 90 days" in gone.text


async def test_a_later_change_starts_the_time_again(env: Env) -> None:
    run = await handed_over(env)
    env.clock.advance(KEEP)
    await env.svc.discard(run.id)
    assert cleanup(env).clean() == []
    env.clock.advance(KEEP - timedelta(days=1))
    env.svc.rate(run.id, "good")
    env.clock.advance(timedelta(days=1))
    assert cleanup(env).clean() == []
    env.clock.advance(KEEP)
    assert cleanup(env).clean() == [run.id]


@pytest.mark.parametrize("state", list(RunState))
async def test_only_runs_that_are_over_lose_their_files(env: Env, state: RunState) -> None:
    run = await handed_over(env)
    set_state(env, run.id, state)
    env.clock.advance(KEEP * 2)
    over = state in {"done", "failed", "cancelled", "paused_by_user", "budget_exhausted"}
    assert cleanup(env).clean() == ([run.id] if over else [])
    assert kept(env, run.id).exists() is not over
    assert (env.svc.run_dir(run.id) / "media").exists() is not over  # the agent's own folder
    assert (env.svc.run_dir(run.id) / "log.jsonl").exists()


@pytest.mark.parametrize("state", list(RunState))
async def test_a_clone_left_by_a_run_that_is_over_goes_after_a_week(env: Env, state: RunState) -> None:
    run = await handed_over(env)
    clone = env.svc.run_dir(run.id) / "repo"
    clone.mkdir()
    (clone / "unsaved.txt").write_text("x")
    set_state(env, run.id, state)
    env.clock.advance(KEEP_CLONE - timedelta(minutes=1))
    cleanup(env).clean()
    assert clone.is_dir()
    env.clock.advance(timedelta(minutes=1))
    cleanup(env).clean()
    over = state in {"done", "failed", "cancelled", "paused_by_user", "budget_exhausted"}
    assert clone.exists() is not over
    assert kept(env, run.id).is_dir()  # the files for you stay 90 days


async def test_installed_packages_of_a_cancelled_run_go_first(env: Env, tmp_path: Path) -> None:
    run = await handed_over(env)
    clone = env.svc.run_dir(run.id) / "repo"
    outside = tmp_path / "outside"
    for file in (
        clone / "app.py",
        clone / "frontend/node_modules/a/node_modules/b/index.js",
        clone / ".venv/pyvenv.cfg",
        clone / "tools/.venv/notes.txt",  # not made by a tool: it may be work
        outside / "pyvenv.cfg",
    ):
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text("x")
    (clone / "node_modules").symlink_to(outside)
    (clone / "venv").symlink_to(outside)
    set_state(env, run.id, RunState.CANCELLED)
    env.clock.advance(KEEP_PACKAGES - timedelta(minutes=1))
    cleanup(env).clean()
    assert (clone / ".venv").is_dir()
    env.clock.advance(timedelta(minutes=1))
    cleanup(env).clean()
    assert not (clone / ".venv").exists() and not (clone / "frontend/node_modules").exists()
    assert (clone / "app.py").exists() and (clone / "tools/.venv/notes.txt").exists()
    assert (outside / "pyvenv.cfg").exists()


async def test_files_of_an_open_question_stay_until_it_is_answered(env: Env) -> None:
    run = await handed_over(env, ask=True)
    await env.svc.merge(run.id)
    env.clock.advance(KEEP)
    assert cleanup(env).clean() == [] and kept(env, run.id).is_dir()
    decisions = repo.ProjectFiles(env.folder).path(repo.DocName.DECISIONS)
    Inbox(env.sm, env.clock, env.bus, env.projects).answer("demo", run.id, "Q1", "A")
    text = decisions.read_bytes()
    decisions.write_bytes(b"\xff\xfe not text")  # unreadable: nobody can tell, so the files stay
    assert cleanup(env).clean() == []
    decisions.write_bytes(text)
    assert cleanup(env).clean() == [run.id]


async def test_what_surplus_does_not_know_stays(env: Env, tmp_path: Path) -> None:
    run = await handed_over(env)
    await env.svc.merge(run.id)
    media = kept(env, run.id).parent
    for name in ("r999", "r01", "mine", "r1.bak", "r" + "9" * 30):
        (media / name).mkdir()
        (media / name / "a.png").write_bytes(PNG)
    env.clock.advance(KEEP)
    with env.sm.begin() as s:
        row = s.get(RunRow, run.id)
        assert row is not None
        row.project_id = "other"
    assert cleanup(env).clean() == [] and kept(env, run.id).is_dir()
    with env.sm.begin() as s:
        row = s.get(RunRow, run.id)
        assert row is not None
        row.project_id = "demo"
    assert cleanup(env).clean() == [run.id]
    assert {p.name for p in media.iterdir()} == {
        ".gitignore",
        "r999",
        "r01",
        "mine",
        "r1.bak",
        "r" + "9" * 30,
    }


@pytest.mark.parametrize("link", ["r1", "media", "runs"])
async def test_links_are_never_followed(env: Env, tmp_path: Path, link: str) -> None:
    run = await handed_over(env)
    await env.svc.merge(run.id)
    where = {"r1": kept(env, 1), "media": kept(env, 1).parent, "runs": kept(env, 1).parent.parent}[link]
    outside = tmp_path / "outside"
    where.rename(outside)
    where.symlink_to(outside)
    env.clock.advance(KEEP)
    assert cleanup(env).clean() == []
    assert [p.read_bytes() for p in outside.rglob("a.png")] == [PNG]


async def test_a_link_inside_a_folder_is_removed_but_not_its_target(env: Env, tmp_path: Path) -> None:
    run = await handed_over(env)
    await env.svc.merge(run.id)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("x")
    (kept(env, run.id) / "link").symlink_to(outside)
    env.clock.advance(KEEP)
    assert cleanup(env).clean() == [run.id]
    assert (outside / "keep.txt").exists()


async def test_it_runs_at_start_and_then_once_a_day(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    c, passes = cleanup(env), []

    def failing() -> list[int]:
        passes.append(env.clock.now())
        raise OSError("disk")

    monkeypatch.setattr(c, "clean", failing)
    with pytest.raises(OSError, match="disk"):
        await c.tick()
    await c.tick()
    env.clock.advance(EVERY - timedelta(minutes=1))
    await c.tick()
    assert len(passes) == 1
    env.clock.advance(timedelta(minutes=1))
    with pytest.raises(OSError, match="disk"):
        await c.tick()
    assert len(passes) == 2


def test_the_server_runs_it(client_for: Callable[[], TestClient]) -> None:
    app = client_for().app
    hooks = app.state.collector.after_ingest  # type: ignore[attr-defined]
    assert any(isinstance(getattr(h, "__self__", None), MediaCleanup) for h in hooks)
