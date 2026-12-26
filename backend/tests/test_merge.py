"""Merging when something is in the way (ADR 0037): real git, a scripted agent, no Podman and no quota."""

from __future__ import annotations

import asyncio
import subprocess
from datetime import timedelta
from pathlib import Path

import pytest
from fixtures.fake_runtime import init, report_block, result
from test_runner_service import Env, add_readings, env, git, git_identity  # noqa: F401 (fixtures)

from surplus.db.models import RunRow
from surplus.projects.service import NewTask
from surplus.runner import gitops
from surplus.runner.service import ConflictingRunError, RunActionError, UnsavedWorkError

LINES = "".join(f"line {i}\n" for i in range(20))


def commit(ws: Path, name: str, content: str, msg: str = "change") -> None:
    (ws / name).write_text(content)
    git(ws, "add", "--", name)
    git(ws, "-c", "user.name=A", "-c", "user.email=a@a.invalid", "commit", "-q", "-m", msg)


def writes(name: str, content: str):  # type: ignore[no-untyped-def]
    def agent(ws: Path, argv: list[str], prompt: str, secrets: dict[str, str]) -> list[str]:
        (ws / "hello.txt").write_text("hi\n")  # the project's test command looks for it
        git(ws, "add", "hello.txt")
        commit(ws, name, content)
        return [init(), result(report_block(summary="Did it."))]

    return agent


def solves(content: str, extra: str | None = None):  # type: ignore[no-untyped-def]
    def agent(ws: Path, argv: list[str], prompt: str, secrets: dict[str, str]) -> list[str]:
        assert "<<<<<<<" in (ws / "app.txt").read_text() and "- app.txt" in prompt and "Did it." in prompt
        (ws / "app.txt").write_text(content)
        if extra:
            (ws / extra).write_text("surprise\n")
        git(ws, "add", "-A")
        git(ws, "-c", "user.name=A", "-c", "user.email=a@a.invalid", "commit", "-q", "--no-edit")
        return [init(), result(report_block(summary="Kept both."))]

    return agent


async def finish(e: Env, run_id: int) -> RunRow:
    if task := e.svc._tasks.get(run_id):
        await asyncio.wait_for(task, 30)
    return e.svc.get(run_id)


async def work(e: Env, content: str = "agent\n") -> RunRow:
    """A finished run that changed app.txt, which starts as twenty lines."""
    commit(e.folder, "app.txt", LINES)
    e.runtime.agents.append(writes("app.txt", content))
    row = await finish(e, (await e.svc.start("demo", "T-001")).id)
    assert row.state == "awaiting_feedback" and row.head_sha
    return row


async def test_edits_in_the_same_file_are_kept_uncommitted(env: Env) -> None:  # noqa: F811
    run = await work(env, LINES.replace("line 0\n", "agent\n"))
    mine = LINES.replace("line 19\n", "mine\n")
    (env.folder / "app.txt").write_text(mine)
    commit_before = git(env.folder, "log", "--format=%s")
    await env.svc.merge(run.id)
    assert (env.folder / "app.txt").read_text() == mine.replace("line 0\n", "agent\n")
    assert "mine" not in git(env.folder, "show", "HEAD:app.txt")  # still the user's to commit
    assert commit_before in git(env.folder, "log", "--format=%s")
    assert not git(env.folder, "stash", "list")


async def test_staged_work_does_not_block(env: Env) -> None:  # noqa: F811
    run = await work(env)
    (env.folder / "README.md").write_text("staged\n")
    git(env.folder, "add", "README.md")
    await env.svc.merge(run.id)
    assert (env.folder / "README.md").read_text() == "staged\n"
    assert "staged" not in git(env.folder, "show", "HEAD:README.md")


@pytest.mark.parametrize("name", ["app.txt", "hello.txt", "ignored"])
async def test_clashing_local_work_is_only_committed_with_permission(env: Env, name: str) -> None:  # noqa: F811
    """A tracked edit, an untracked file and an ignored file: git would overwrite the last one silently."""
    run = await work(env)
    if name == "ignored":
        name = "hello.txt"
        (env.folder / ".git/info/exclude").write_text("hello.txt\n")
    (env.folder / name).write_text("mine\n")
    (env.folder / "README.md").write_text("also mine\n")
    head = git(env.folder, "rev-parse", "HEAD")
    with pytest.raises(UnsavedWorkError) as err:
        await env.svc.merge_or_fix(run.id)
    assert err.value.files == [name]
    assert (env.folder / name).read_text() == "mine\n" and git(env.folder, "rev-parse", "HEAD") == head
    assert env.svc.get(run.id).resolution is None

    both = "both\n"

    def agent(ws: Path, argv: list[str], prompt: str, secrets: dict[str, str]) -> list[str]:
        (ws / name).write_text(both)
        git(ws, "add", "-A")
        git(ws, "-c", "user.name=A", "-c", "user.email=a@a.invalid", "commit", "-q", "--no-edit")
        return [init(), result(report_block())]

    env.runtime.agents.append(agent)
    await env.svc.merge_or_fix(run.id, save_local=True)
    fix = env.svc.fix_of(run.id)
    assert fix is not None
    await finish(env, fix.id)
    assert env.svc.get(run.id).resolution == "merged"
    assert (env.folder / name).read_text() == both
    assert git(env.folder, "status", "--porcelain", "-uno").strip() == "M README.md"  # not part of it
    assert "mine" in git(env.folder, "log", "-p", "--format=%s", "-m", "--", name)  # and in the history


async def test_another_branch_checked_out(env: Env) -> None:  # noqa: F811
    run = await work(env)
    git(env.folder, "checkout", "-q", "-b", "other")
    (env.folder / "app.txt").write_text("busy here\n")
    await env.svc.merge(run.id)
    assert git(env.folder, "show", "main:app.txt") == "agent\n"
    assert git(env.folder, "log", "-1", "--format=%P", "main").count(" ") == 1  # a real merge commit
    assert git(env.folder, "branch", "--show-current").strip() == "other"
    assert (env.folder / "app.txt").read_text() == "busy here\n"


async def test_a_merge_of_the_user_is_never_aborted(env: Env) -> None:  # noqa: F811
    run = await work(env)
    git(env.folder, "checkout", "-q", "-b", "side")
    commit(env.folder, "side.txt", "side\n")
    git(env.folder, "checkout", "-q", "main")
    git(env.folder, "merge", "-q", "--no-ff", "--no-commit", "side")
    with pytest.raises(RunActionError, match="in the middle of a merge"):
        await env.svc.merge(run.id)
    assert (env.folder / ".git/MERGE_HEAD").exists() and (env.folder / "side.txt").exists()


async def test_claude_solves_a_conflict_and_surplus_merges(env: Env) -> None:  # noqa: F811
    run = await work(env)
    commit(env.folder, "app.txt", "newer\n")
    (env.folder / "README.md").write_text("local edit\n")
    with pytest.raises(ConflictingRunError, match=r"app\.txt"):
        await env.svc.merge(run.id)  # the command line only says so
    env.runtime.agents.append(solves("newer\nagent\n"))
    asked = await env.svc.merge_or_fix(run.id)
    assert (asked.state, asked.resolution) == ("awaiting_feedback", "merging")
    fix = env.svc.fix_of(run.id)
    assert fix is not None and fix.mode == "merge" and fix.parent_run_id == run.id
    assert (await env.svc.merge_or_fix(run.id)).resolution == "merging"  # a second tap starts nothing
    fix = await finish(env, fix.id)
    assert (fix.state, fix.resolution, fix.error) == ("done", "merged", None)
    assert env.svc.get(run.id).resolution == "merged"
    assert (env.folder / "app.txt").read_text() == "newer\nagent\n"
    assert (env.folder / "README.md").read_text() == "local edit\n"
    assert len(env.svc.list_runs()) == 2


@pytest.mark.parametrize(
    ("agent", "why"),
    [
        (solves("newer\nagent\n", extra="other.txt"), "also changed other.txt"),
        (lambda ws, argv, p, s: [init(), result(report_block())], "conflicts are left in app.txt"),
        (solves("<<<<<<< HEAD\nnewer\n"), "conflicts are left in app.txt"),
    ],
)
async def test_a_doubtful_result_waits_for_the_user(env: Env, agent, why: str) -> None:  # type: ignore[no-untyped-def]  # noqa: F811
    run = await work(env)
    commit(env.folder, "app.txt", "newer\n")
    env.runtime.agents.append(agent)
    await env.svc.merge_or_fix(run.id)
    fix = env.svc.fix_of(run.id)
    assert fix is not None
    fix = await finish(env, fix.id)
    assert fix.state == "awaiting_feedback" and why in (fix.error or "")
    assert (env.folder / "app.txt").read_text() == "newer\n"
    with pytest.raises(RunActionError, match="already contains this work"):
        await env.svc.merge_or_fix(run.id)
    # The user looked at it and presses Merge: both are done.
    await env.svc.merge_or_fix(fix.id)
    assert env.svc.get(run.id).resolution == env.svc.get(fix.id).resolution == "merged"


async def test_surplus_never_merges_a_solution_into_itself(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    monkeypatch.setattr("surplus.runner.service.SOURCE_ROOT", env.folder.resolve())
    run = await work(env)
    commit(env.folder, "app.txt", "newer\n")
    env.runtime.agents.append(solves("newer\nagent\n"))
    await env.svc.merge_or_fix(run.id)
    fix = env.svc.fix_of(run.id)
    assert fix is not None
    assert "outside the sandbox" in ((await finish(env, fix.id)).error or "")


async def test_an_aborted_merge_goes_back_to_the_user(env: Env) -> None:  # noqa: F811
    run = await work(env)
    commit(env.folder, "app.txt", "newer\n")

    def gives_up(ws: Path, argv: list[str], prompt: str, secrets: dict[str, str]) -> list[str]:
        subprocess.run(["git", "-C", str(ws), "merge", "--abort"], check=True)
        return [init(), result(report_block())]

    env.runtime.agents.append(gives_up)
    await env.svc.merge_or_fix(run.id)
    fix = env.svc.fix_of(run.id)
    assert fix is not None
    assert (await finish(env, fix.id)).resolution == "discarded"
    row = env.svc.get(run.id)
    assert row.state == "awaiting_feedback" and row.resolution is None and "not solved" in (row.error or "")
    assert gitops.branch_exists(env.folder, run.branch or "")


async def test_the_request_waits_until_an_agent_may_run(env: Env) -> None:  # noqa: F811
    run = await work(env)
    commit(env.folder, "app.txt", "newer\n")
    env.clock.advance(timedelta(minutes=1))
    add_readings(env.sm, env.clock, five=99.0)
    await env.svc.merge_or_fix(run.id)
    assert env.svc.fix_of(run.id) is None and env.svc.get(run.id).resolution == "merging"
    env.clock.advance(timedelta(minutes=1))
    add_readings(env.sm, env.clock, five=10.0)
    env.runtime.agents.append(solves("newer\nagent\n"))
    await env.svc.advance_merges()  # the dispatcher's next tick
    fix = env.svc.fix_of(run.id)
    assert fix is not None
    await finish(env, fix.id)
    assert env.svc.get(run.id).resolution == "merged"


async def test_discard_while_claude_is_on_it(env: Env) -> None:  # noqa: F811
    run = await work(env)
    commit(env.folder, "app.txt", "newer\n")
    env.runtime.line_delay = 5
    env.runtime.agents.append(solves("newer\nagent\n"))
    await env.svc.merge_or_fix(run.id)
    fix = env.svc.fix_of(run.id)
    assert fix is not None
    assert (await env.svc.discard(run.id)).resolution == "discarded"
    assert env.svc.get(fix.id).state == "cancelled"
    await env.svc.advance_merges()
    assert (env.folder / "app.txt").read_text() == "newer\n" and env.svc.active_count() == 0


def solves_any(content: str):  # type: ignore[no-untyped-def]
    def agent(ws: Path, argv: list[str], prompt: str, secrets: dict[str, str]) -> list[str]:
        assert "<<<<<<<" in (ws / "app.txt").read_text()
        (ws / "app.txt").write_text(content)
        git(ws, "add", "-A")
        git(ws, "-c", "user.name=A", "-c", "user.email=a@a.invalid", "commit", "-q", "--no-edit")
        return [init(), result(report_block(summary="Did it."))]

    return agent


async def two_that_conflict(e: Env, monkeypatch: pytest.MonkeyPatch) -> tuple[RunRow, RunRow]:
    """Two finished runs that both conflict with newer work, in Surplus's own source: the user merges the results."""
    monkeypatch.setattr("surplus.runner.service.SOURCE_ROOT", e.folder.resolve())
    first = await work(e, "one\n")
    e.runtime.agents.append(writes("app.txt", "two\n"))
    [task] = e.projects.add_tasks("demo", [NewTask("Say more")])
    second = await finish(e, (await e.svc.start("demo", task)).id)
    commit(e.folder, "app.txt", "newer\n")
    return first, second


async def combined(e: Env, run_id: int) -> RunRow:
    fix = e.svc.fix_of(run_id)
    assert fix is not None
    return await finish(e, fix.id)


async def test_conflicts_are_combined_one_run_at_a_time(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    first, second = await two_that_conflict(env, monkeypatch)
    monkeypatch.setattr(env.svc, "parallel_limit", lambda: 4)
    env.runtime.agents += [solves_any("newer one\n"), solves_any("newer one two\n")]
    await env.svc.merge_or_fix(first.id)
    await env.svc.merge_or_fix(second.id)  # while the first is being combined
    fix = await combined(env, first.id)
    assert env.svc.fix_of(second.id) is None and env.svc.merge_after == {second.id: fix.id}
    await env.svc.advance_merges()  # it is ready, and waits for the user
    assert env.svc.fix_of(second.id) is None and env.svc.merge_after == {second.id: fix.id}

    await env.svc.merge_or_fix(fix.id)
    await env.svc.advance_merges()
    assert env.svc.merge_after == {}
    last = await combined(env, second.id)
    await env.svc.merge_or_fix(last.id)
    assert (env.folder / "app.txt").read_text() == "newer one two\n"
    assert len(env.svc.list_runs()) == 4  # nothing was combined twice


async def test_outdated_combined_runs_do_not_wait_for_each_other(
    env: Env,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first, second = await two_that_conflict(env, monkeypatch)
    # Both were combined at once, as before ADR 0066, and then newer work came in.
    env.runtime.agents += [solves_any("newer one\n"), solves_any("newer two\n")]
    fixes = []
    with monkeypatch.context() as m:  # `monkeypatch.undo` would also take away the git identity of the tests
        m.setattr(env.svc, "_comes_first", lambda row: None)
        for run in (first, second):
            await env.svc.merge_or_fix(run.id)
            fixes.append(await combined(env, run.id))
    commit(env.folder, "app.txt", "newest\n")

    env.runtime.agents.append(solves_any("newest two\n"))
    await env.svc.merge_or_fix(fixes[1].id)
    again = await combined(env, fixes[1].id)
    assert again.state == "awaiting_feedback" and again.parent_run_id == fixes[1].id
    await env.svc.merge_or_fix(fixes[0].id)  # now there is one that merges cleanly: that one goes first
    assert env.svc.merge_after == {fixes[0].id: again.id}
    env.runtime.agents.append(solves_any("newest one\n"))
    await env.svc.discard(again.id)
    await env.svc.advance_merges()
    assert env.svc.fix_of(fixes[0].id) is not None
    await combined(env, fixes[0].id)


async def test_a_merge_that_cannot_go_on_says_why(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    first, _ = await two_that_conflict(env, monkeypatch)
    ready = env.svc._runtime_problems
    monkeypatch.setattr(env.svc, "_runtime_problems", lambda limits: ["Surplus is paused; resume first"])
    await env.svc.merge_or_fix(first.id)
    assert env.svc.merge_waits == {first.id: "Surplus is paused; resume first"}
    monkeypatch.setattr(env.svc, "_runtime_problems", ready)
    env.runtime.agents.append(solves_any("newer one\n"))
    await env.svc.advance_merges()
    assert env.svc.merge_waits == {}
    await combined(env, first.id)
