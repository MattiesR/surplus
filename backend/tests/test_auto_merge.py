"""Merging safe work without the user, and undoing it (ADR 0067): real git, scripted agents, no quota."""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from pathlib import Path

import pytest
from fixtures.fake_runtime import init, limits, report_block, result
from test_merge import commit
from test_runner_service import (  # noqa: F401 (fixtures)
    Env,
    check_block,
    checker,
    env,
    git,
    git_identity,
    hello_agent,
    run_to_end,
    set_runner,
)

from surplus.db.models import RunRow
from surplus.runner import auto_merge
from surplus.runner.auto_merge import AFTER_CHECKS, Finished, why_not
from surplus.runner.service import RunActionError

GOOD = Finished("ready", "pass", 0, AFTER_CHECKS, False, False, ["src/app.py", "docs/claude.md.txt"])


@pytest.mark.parametrize(
    ("change", "why"),
    [
        ({"check": "needs_user"}, "did not find it ready"),
        ({"check": "not_checked"}, "did not find it ready"),
        ({"check": None}, "did not find it ready"),
        ({"tests": "none"}, "no test run that passed"),
        ({"tests": "fail"}, "no test run that passed"),
        ({"questions": 1}, "asks you something"),
        ({"own_source": True}, "outside the sandbox"),
        ({"checked_runs": AFTER_CHECKS - 1}, "only 19 of the first 20"),
        ({"base_moved": True}, "never tested"),
        ({"files": ["a.py", "sub/.claude/settings.json"]}, "programs on your computer act on: sub/.claude"),
        ({"files": ["CLAUDE.md"]}, "CLAUDE.md"),
        ({"files": [".github/workflows/ci.yml"]}, "ci.yml"),
        ({"files": [".envrc"]}, ".envrc"),
    ],
)
def test_everything_else_waits_for_the_user(change: dict[str, object], why: str) -> None:
    assert why_not(GOOD) is None
    assert why in (why_not(replace(GOOD, **change)) or "")  # type: ignore[arg-type]


def quiet_agent(ws: Path, argv: list[str], prompt: str, secrets: dict[str, str]) -> list[str]:
    """Says hello and asks nothing, unlike `hello_agent`."""
    hello_agent()(ws, argv, prompt, secrets)
    return [init(), limits(12, 5), result(report_block(questions=[], next_suggestions=[]))]


async def finished(e: Env, monkeypatch: pytest.MonkeyPatch, second: object = None, on: bool = True) -> RunRow:
    monkeypatch.setattr(e.svc, "checked_runs", lambda: AFTER_CHECKS)
    set_runner(e, check_runs=True, auto_merge=on)
    e.runtime.agents += [quiet_agent, second or checker()]  # type: ignore[list-item]
    return await run_to_end(e)


def log_text(e: Env, run: RunRow) -> str:
    return " ".join(x["text"] for x in e.svc.log_entries(run.id))


def reported(e: Env, seen: list[tuple[int, str, str | None]]) -> None:
    publish = e.bus.publish

    def spy(event):  # type: ignore[no-untyped-def]
        if event.type == "run.reported":
            row = e.svc.get(event.data["id"])
            seen.append((row.id, row.state, row.resolution))
        publish(event)

    e.bus.publish = spy  # type: ignore[method-assign]


async def test_safe_work_is_merged_and_can_be_undone(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    seen: list[tuple[int, str, str | None]] = []
    reported(env, seen)
    run = await finished(env, monkeypatch)
    assert (run.state, run.resolution, run.auto_merged, run.error) == ("done", "merged", True, None)
    assert seen == [(run.id, "done", "merged")]  # one message, and it says how it ended
    assert (env.folder / "hello.txt").exists()

    # Newer work, and work that is in no commit, both stay.
    commit(env.folder, "newer.txt", "newer\n")
    (env.folder / "README.md").write_text("mine\n")
    undone = await env.svc.undo_merge(run.id)
    assert (undone.state, undone.resolution) == ("done", "undone")
    assert not (env.folder / "hello.txt").exists() and (env.folder / "newer.txt").exists()
    assert (env.folder / "README.md").read_text() == "mine\n"
    assert git(env.folder, "log", "-1", "--format=%s").startswith("Undo the merge of surplus/T-001")
    backlog = env.projects.snapshot("demo").backlog
    assert backlog is not None
    task = backlog.get("T-001")
    assert task.proposed and not task.done and "then undone" in task.notes[-1]
    with pytest.raises(RunActionError, match="only a run that Surplus merged"):
        await env.svc.undo_merge(run.id)


async def test_the_user_can_undo_their_own_merge_on_another_branch(
    env: Env,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run = await finished(env, monkeypatch, on=False)
    assert run.state == "awaiting_feedback" and run.error is None
    await env.svc.merge(run.id)
    target = git(env.folder, "rev-parse", "--abbrev-ref", "HEAD").strip()
    git(env.folder, "checkout", "-q", "-b", "side")
    await env.svc.undo_merge(run.id)
    assert (env.folder / "hello.txt").exists()  # the branch on the screen is not the user's target
    assert "hello.txt" not in git(env.folder, "ls-tree", "--name-only", target)


async def test_undo_changes_nothing_when_something_is_in_the_way(
    env: Env,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run = await finished(env, monkeypatch)
    (env.folder / "hello.txt").write_text("my own text\n")
    with pytest.raises(RunActionError, match="uncommitted changes in files"):
        await env.svc.undo_merge(run.id)
    commit(env.folder, "hello.txt", "built on it\n")
    head = git(env.folder, "rev-parse", "HEAD")
    with pytest.raises(RunActionError, match=r"newer work on .* builds on it, in hello\.txt"):
        await env.svc.undo_merge(run.id)
    assert git(env.folder, "rev-parse", "HEAD") == head and env.svc.get(run.id).resolution == "merged"


async def test_work_on_an_older_version_waits(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    def meanwhile(ws: Path, argv: list[str], prompt: str, secrets: dict[str, str]) -> list[str]:
        commit(env.folder, "newer.txt", "newer\n")
        return checker()(ws, argv, prompt, secrets)

    seen: list[tuple[int, str, str | None]] = []
    reported(env, seen)
    run = await finished(env, monkeypatch, meanwhile)
    assert run.state == "awaiting_feedback" and run.error is None
    assert "changed since the run started" in log_text(env, run)
    assert seen == [(run.id, "awaiting_feedback", None)]


async def test_of_two_runs_that_end_together_only_one_is_merged(
    env: Env,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run = await finished(env, monkeypatch, on=False)
    git(env.folder, "branch", "other", run.branch or "")
    with env.sm() as s:
        copy = {c.name: getattr(run, c.name) for c in RunRow.__table__.columns if c.name != "id"}
        s.add(twin := RunRow(**{**copy, "branch": "other"}))
        s.commit()
        second = twin.id
    ends = await asyncio.gather(
        env.svc.merge(run.id, by_itself=True), env.svc.merge(second, by_itself=True), return_exceptions=True
    )
    assert isinstance(ends[0], RunRow) and ends[0].auto_merged
    assert isinstance(ends[1], RunActionError) and "never tested" in str(ends[1])


async def test_a_doubt_of_the_checker_is_no_error(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    run = await finished(env, monkeypatch, checker(final=check_block(problems=["It is slow."])))
    assert (run.state, run.error) == ("awaiting_feedback", None)


async def test_only_finished_checks_count(env: Env) -> None:  # noqa: F811
    set_runner(env, check_runs=True, auto_merge=True)
    env.runtime.agents += [quiet_agent, checker()]
    run = await run_to_end(env)
    assert env.svc.checked_runs() == 1 and "only 1 of the first 20" in log_text(env, run)
    env.svc._update(run.id, check_json=json.dumps({"status": "not_checked", "summary": "x"}))
    assert env.svc.checked_runs() == 0
    assert auto_merge.AFTER_CHECKS == 20
