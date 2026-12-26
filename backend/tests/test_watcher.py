"""The file watcher: edits from outside, also while it starts watching another folder."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator, Callable
from pathlib import Path

import pytest
from test_runner_service import Env, env, git_identity  # noqa: F401 - fixtures

from surplus.projects import repo, watcher
from surplus.projects.watcher import ProjectWatcher


@contextlib.asynccontextmanager
async def watching(e: Env) -> AsyncIterator[ProjectWatcher]:
    w = ProjectWatcher(e.projects.registry)
    task = asyncio.create_task(w.run_forever())
    try:
        await asyncio.sleep(0.3)
        yield w
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


async def until(ok: Callable[[], bool]) -> None:
    async with asyncio.timeout(5):
        while not ok():
            await asyncio.sleep(0.02)


def edit(e: Env, title: str) -> None:
    with (e.folder / ".surplus/backlog.md").open("a") as f:
        f.write(f"- [ ] T-050 (P1) {title}\n")


def tasks(e: Env) -> int:
    return e.projects.registry.task_counts()["demo"].get("open", 0)


async def test_an_edit_while_the_watcher_starts_again_is_not_lost(
    env: Env,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    starts: list[tuple[object, ...]] = []
    real = watcher.awatch

    def awatch(*dirs: Path, **kw: object):  # type: ignore[no-untyped-def]
        starts.append(dirs)
        if len(starts) == 2:
            edit(env, "Written between two watches")
        return real(*dirs, **kw)  # type: ignore[arg-type]

    monkeypatch.setattr(watcher, "awatch", awatch)
    async with watching(env) as w:
        before = tasks(env)
        other = tmp_path / "elsewhere"
        other.mkdir()
        repo.create(other, repo.NewProject(name="Elsewhere"), git_init_if_needed=True, project_id="elsewhere")
        env.projects.registry.index(other, registered=True)
        await asyncio.to_thread(w.restart)  # from a worker thread, as the API does
        await until(lambda: tasks(env) == before + 1)
        assert len(starts) == 2 and other / ".surplus" in starts[1]


async def test_a_project_in_a_watched_folder_needs_no_new_watch(env: Env) -> None:  # noqa: F811
    async with watching(env) as w:
        await asyncio.to_thread(w.restart)
        await asyncio.sleep(0)
        assert not w._restart.is_set()
