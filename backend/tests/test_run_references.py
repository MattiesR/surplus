"""Reference files reach every kind of run (ADR 0059): real git, a scripted agent, no Podman and no quota."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from pathlib import Path

import pytest
from fixtures.fake_runtime import init, report_block, result
from test_merge import commit, solves, work
from test_runner_service import (  # noqa: F401 (fixtures)
    Env,
    env,
    git_identity,
    hello_agent,
    more_agent,
    run_to_end,
    set_runner,
)

from surplus.db.models import RunRow
from surplus.projects import references as refs
from surplus.runner.container import RunContainerSpec

PNG = b"\x89PNG\r\n\x1a\n" + b"p" * 20
Agent = Callable[[Path, list[str], str, dict[str, str]], list[str]]


def put(e: Env, name: str, task: str | None = None, note: str = "") -> None:
    up = refs.Upload(e.folder, name, task, len(PNG))
    try:
        up.write(PNG)
        up.finish(note)
    finally:
        up.close()


def spy(seen: list[str], agent: Agent) -> Agent:
    def wrapped(ws: Path, argv: list[str], prompt: str, secrets: dict[str, str]) -> list[str]:
        seen.append(prompt)
        return agent(ws, argv, prompt, secrets)

    return wrapped


def container(e: Env, run: RunRow) -> RunContainerSpec:
    return e.runtime.specs[e.svc.container_name(run.id)]


def log_text(e: Env, run: RunRow) -> str:
    return "\n".join(str(entry["text"]) for entry in e.svc.log_entries(run.id))


async def test_a_run_gets_the_files_of_the_project_and_its_task(env: Env) -> None:  # noqa: F811
    put(env, "brand.png")
    put(env, "menu.png", "T-001", "copy this layout")
    put(env, "other.png", "T-002")
    seen: list[str] = []
    env.runtime.agents.append(spy(seen, hello_agent()))
    run = await run_to_end(env)
    assert run.exit_reason == "completed", run.error
    assert container(env, run).references == env.folder / ".surplus/references"
    assert "`/references/T-001/menu.png` (image/png, for this task): copy this layout" in seen[0]
    assert "`/references/brand.png`" in seen[0] and "other.png" not in seen[0]


@pytest.mark.parametrize("task", [None, "T-002"])
async def test_no_mount_without_files_for_the_run(env: Env, task: str | None) -> None:  # noqa: F811
    if task:
        put(env, "other.png", task)
    seen: list[str] = []
    env.runtime.agents.append(spy(seen, hello_agent()))
    run = await run_to_end(env)
    assert container(env, run).references is None and "/references" not in seen[0]


async def test_a_split_run_gets_them(env: Env) -> None:  # noqa: F811
    put(env, "menu.png", "T-001")
    seen: list[str] = []
    env.runtime.agents.append(
        spy(seen, lambda ws, argv, p, s: [init(), result(report_block(tests="none", questions=[]))])
    )
    run = await env.svc.start("demo", "T-001", mode="split")
    await asyncio.wait_for(env.svc._tasks[run.id], 30)
    assert container(env, run).references is not None
    assert "split the task" in seen[0] and "`/references/T-001/menu.png`" in seen[0]


async def test_a_continued_run_gets_the_files_as_they_are_now(env: Env) -> None:  # noqa: F811
    set_runner(env, max_five_hour_pct=90)
    env.runtime.agents.append(hello_agent(final="no json", five=91.0))
    first = await run_to_end(env)
    assert container(env, first).references is None
    put(env, "menu.png", "T-001", "added after the first run")
    seen: list[str] = []
    env.runtime.agents.append(spy(seen, more_agent({})))
    child = await env.svc.continue_run(first.id, 95)
    await asyncio.wait_for(env.svc._tasks[child.id], 30)
    assert container(env, child).references == env.folder / ".surplus/references"
    assert "allowed you to continue" in seen[0] and "added after the first run" in seen[0]


async def test_a_merge_run_gets_them(env: Env) -> None:  # noqa: F811
    run = await work(env)
    commit(env.folder, "app.txt", "newer\n")
    put(env, "menu.png", "T-001")
    seen: list[str] = []
    env.runtime.agents.append(spy(seen, solves("newer\nagent\n")))
    await env.svc.merge_or_fix(run.id)
    fix = env.svc.fix_of(run.id)
    assert fix is not None
    await asyncio.wait_for(env.svc._tasks[fix.id], 30)
    assert container(env, fix).references == env.folder / ".surplus/references"
    assert "Finish this merge" in seen[0] and "`/references/T-001/menu.png`" in seen[0]


async def test_a_linked_folder_is_never_mounted(env: Env, tmp_path: Path) -> None:  # noqa: F811
    private = tmp_path / "private"
    private.mkdir()
    (private / "a.png").write_bytes(PNG)
    (env.folder / ".surplus/references").symlink_to(private)
    env.runtime.agents.append(hello_agent())
    run = await run_to_end(env)
    assert run.exit_reason == "completed" and container(env, run).references is None
    assert "does not get the reference files" in log_text(env, run)


async def test_files_that_cannot_be_used_are_named_in_the_log(env: Env) -> None:  # noqa: F811
    put(env, "menu.png", "T-001")
    put(env, "other.png", "T-002")
    folder = env.folder / ".surplus/references"
    (folder / "T-001/page.html").write_text("<p>")
    (folder / "T-002/theirs.html").write_text("<p>")
    env.runtime.agents.append(hello_agent())
    run = await run_to_end(env)
    text = log_text(env, run)
    assert "reference file T-001/page.html is not used" in text and "theirs.html" not in text


def test_a_folder_podman_cannot_mount_does_not_fail_the_run(env: Env) -> None:  # noqa: F811
    put(env, "menu.png", "T-001")
    odd = env.folder.rename(env.folder.with_name("a:b"))
    assert env.svc._reference_files(1, odd, "T-001") == []
    assert "colon" in str(env.svc.log_entries(1))
