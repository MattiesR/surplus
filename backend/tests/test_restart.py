# ruff: noqa: F811 - the run fixtures (`env`) are imported from test_runner_service
"""Surplus restarts itself for its own new code, and starts no run on old code (T-172, ADR 0061).

`systemctl` is a script on PATH that writes down how it was called."""

from __future__ import annotations

import asyncio
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from test_autopilot import make, settle, turn_on
from test_merge import work
from test_runner_service import Env, env, git, git_identity, hello_agent, run_to_end  # noqa: F401 - fixtures

from surplus import install, restart
from surplus.api.app import create_app
from surplus.api.auth import load_or_create_token
from surplus.chat.service import ChatBusyError, ChatService
from surplus.clock import FakeClock
from surplus.config import Paths, Settings
from surplus.restart import RECHECK_EVERY, RESTART_WITHIN, SelfRestart, check_argv, run_check
from surplus.runner.service import MERGING, PreflightError, RunActionError
from surplus.source import PACKAGE, RunningSource

ASKED = "--user --no-block restart surplus.service"


@pytest.fixture
def checkout(tmp_path: Path, git_identity: None) -> Path:
    """A small stand-in for Surplus's own repository."""
    root = tmp_path / "checkout"
    (root / "backend" / "surplus" / "prompts").mkdir(parents=True)
    git(tmp_path, "init", "-q", str(root))
    (root / "backend" / "surplus" / "prompts" / "rules.md.j2").write_text("rules\n")
    (root / "uv.lock").write_text("lock\n")
    commit(root, "x = 1\n")
    return root


def commit(root: Path, text: str, name: str = "backend/surplus/app.py") -> None:
    (root / name).write_text(text)
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "change")


def running(root: Path) -> RunningSource:
    return RunningSource(root / "backend" / "surplus", root / "uv.lock")


@pytest.fixture
def systemctl(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Returns the file with one line per call. `systemctl.fail` next to it makes the calls fail."""
    folder = tmp_path / "bin"
    folder.mkdir()
    calls = folder / "calls"
    calls.touch()
    script = folder / "systemctl"
    script.write_text(
        f'#!/bin/sh\necho "$*" >> {calls}\n'
        f'[ -e {folder}/systemctl.fail ] && {{ echo "no bus" >&2; exit 1; }}\nexit 0\n'
    )
    script.chmod(0o755)
    monkeypatch.setenv("PATH", f"{folder}:/usr/local/bin:/usr/bin:/bin")
    monkeypatch.setenv("SURPLUS_SERVICE", "1")
    return calls


@dataclass
class Check:
    """Stands in for the separate process; `answers` are used up first, then the new code is fine."""

    answers: list[str | None] = field(default_factory=list)
    calls: list[bool] = field(default_factory=list)

    async def __call__(self, root: Path, new_packages: bool) -> str | None:
        self.calls.append(new_packages)
        return self.answers.pop(0) if self.answers else None


def restarter(e: Env, root: Path, check: Check | None = None) -> SelfRestart:
    r = SelfRestart(e.sm, e.clock, e.bus, running(root), e.svc, ChatService("claude", root), check or Check())
    e.svc.new_code = r.block_reason
    return r


def asked(calls: Path) -> list[str]:
    return calls.read_text().splitlines()


# ---------------------------------------------------------------- what counts as new code


def test_only_committed_code_counts(checkout: Path) -> None:
    source = running(checkout)
    app = checkout / "backend" / "surplus" / "app.py"
    app.write_text("x = 2  # half fini")
    assert source.changed() and source.new_code() is None
    commit(checkout, "x = 2\n")
    new = source.new_code()
    assert new is not None and new.uncommitted == () and not new.new_packages
    app.write_text("x = 3\n")
    dirty = source.new_code()
    assert dirty is not None and dirty.uncommitted == ("backend/surplus/app.py",)
    assert dirty.version == new.version
    commit(checkout, "x = 1\n")  # reverted
    assert source.new_code() is None


def test_docs_are_not_code_but_prompts_migrations_and_the_lockfile_are(checkout: Path) -> None:
    source = running(checkout)
    commit(checkout, "docs\n", "README.md")
    commit(checkout, "<html>", "backend/surplus/index.html")
    assert source.new_code() is None
    (checkout / "backend" / "surplus" / "versions").mkdir()
    for name in ("backend/surplus/prompts/rules.md.j2", "backend/surplus/versions/0099_x.py", "uv.lock"):
        source = running(checkout)
        commit(checkout, "new\n", name)
        new = source.new_code()
        assert new is not None and new.new_packages is (name == "uv.lock"), name
        assert running(checkout).new_code() is None


def test_committing_what_already_runs_is_not_new(checkout: Path) -> None:
    (checkout / "backend" / "surplus" / "app.py").write_text("x = 2\n")
    source = running(checkout)
    commit(checkout, "x = 2\n")
    assert source.new_code() is None and not source.changed()


def test_without_git_there_is_only_the_note(checkout: Path) -> None:
    shutil.rmtree(checkout / ".git")
    source = running(checkout)
    (checkout / "backend" / "surplus" / "app.py").write_text("x = 2\n")
    assert source.changed() and source.new_code() is None


# ---------------------------------------------------------------- the restart


async def test_restarts_once_when_nothing_is_working(env: Env, checkout: Path, systemctl: Path) -> None:
    check = Check()
    r = restarter(env, checkout, check)
    await r.tick()
    assert asked(systemctl) == [] and check.calls == []
    commit(checkout, "x = 2\n")
    await r.tick()
    assert asked(systemctl) == [ASKED] and check.calls == [False]
    await r.tick()  # systemd is stopping this process now
    assert len(asked(systemctl)) == 1
    note = r.note()
    assert note is not None and note.automatic and note.waiting_for == []


async def test_a_restart_that_does_not_happen_is_not_repeated(
    env: Env, checkout: Path, systemctl: Path
) -> None:
    r = restarter(env, checkout)
    commit(checkout, "x = 2\n")
    await r.tick()
    env.clock.advance(RESTART_WITHIN)
    await r.tick()
    note = r.note()
    assert note is not None and not note.automatic and note.problem == "systemd did not restart Surplus"
    assert not env.svc.restarting and not r.chat.restarting  # the old server is usable again

    # Another process with the old code, for the same version: the database remembers it.
    commit(checkout, "x = 1\n")
    again = restarter(env, checkout)
    commit(checkout, "x = 2\n")
    for _ in range(3):
        await again.tick()
    assert len(asked(systemctl)) == 1
    assert "already restarted once" in (env.svc.new_code() or "")

    commit(checkout, "x = 3\n")  # other code may restart again
    await again.tick()
    assert len(asked(systemctl)) == 2


async def test_systemctl_errors_are_shown(env: Env, checkout: Path, systemctl: Path) -> None:
    (systemctl.parent / "systemctl.fail").touch()
    r = restarter(env, checkout)
    commit(checkout, "x = 2\n")
    for _ in range(3):
        await r.tick()
    assert len(asked(systemctl)) == 1
    note = r.note()
    assert note is not None and note.problem == "systemctl failed: no bus" and not env.svc.restarting


async def test_a_systemctl_that_the_restart_itself_ends_is_no_error(
    env: Env, checkout: Path, systemctl: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "surplus.install.systemctl", lambda *a: subprocess.CompletedProcess(a, -15, stdout="", stderr="")
    )
    r = restarter(env, checkout)
    commit(checkout, "x = 2\n")
    await r.tick()
    note = r.note()
    assert note is not None and note.problem is None and env.svc.restarting  # nothing new may start now


async def test_a_manual_serve_only_says_so(
    env: Env, checkout: Path, systemctl: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("SURPLUS_SERVICE")
    check = Check()
    r = restarter(env, checkout, check)
    commit(checkout, "x = 2\n")
    await r.tick()
    assert asked(systemctl) == [] and check.calls == []
    note = r.note()
    assert note is not None and note.blocks_runs and not note.automatic and not note.service
    assert "surplus serve" in (r.block_reason() or "")


async def test_code_that_cannot_start_keeps_the_old_server(env: Env, checkout: Path, systemctl: Path) -> None:
    check = Check(["ModuleNotFoundError: No module named 'x'"])
    r = restarter(env, checkout, check)
    commit(checkout, "import x\n")
    await r.tick()
    await r.tick()
    assert asked(systemctl) == [] and len(check.calls) == 1
    note = r.note()
    assert note is not None and note.problem is not None and not note.automatic
    assert "cannot start: ModuleNotFoundError" in note.problem
    with pytest.raises(PreflightError, match="No module named 'x'"):
        await env.svc.start("demo", "T-001")
    # A package that could not be downloaded may be there later.
    env.clock.advance(RECHECK_EVERY)
    await r.tick()
    assert len(check.calls) == 2 and asked(systemctl) == [ASKED]


async def test_uncommitted_changes_are_never_started_by_themselves(
    env: Env, checkout: Path, systemctl: Path
) -> None:
    r = restarter(env, checkout)
    commit(checkout, "x = 2\n")
    (checkout / "backend" / "surplus" / "app.py").write_text("x = 3  # half fini")
    await r.tick()
    note = r.note()
    assert asked(systemctl) == [] and note is not None
    assert "not committed: backend/surplus/app.py" in (note.problem or "")
    (checkout / "backend" / "surplus" / "app.py").write_text("x = 2\n")
    await r.tick()
    assert asked(systemctl) == [ASKED]


async def test_a_merge_during_the_check_is_checked_too(env: Env, checkout: Path, systemctl: Path) -> None:
    check = Check()
    r = restarter(env, checkout, check)

    async def slow(root: Path, new_packages: bool) -> str | None:
        r._check = check
        commit(checkout, "x = 3\n")
        return None

    r._check = slow
    commit(checkout, "x = 2\n")
    await r.tick()
    assert asked(systemctl) == []
    await r.tick()
    assert len(check.calls) == 1 and asked(systemctl) == [ASKED]


# ---------------------------------------------------------------- waiting for work, and holding back new runs


async def test_waits_for_a_run_and_starts_no_other(
    env: Env, checkout: Path, systemctl: Path, paths: Paths
) -> None:
    r = restarter(env, checkout)
    dispatcher, _ = make(env, paths)
    turn_on(env)
    env.runtime.agents.append(hello_agent())
    row = await env.svc.start("demo", "T-001")
    commit(checkout, "x = 2\n")
    await r.tick()
    note = r.note()
    assert asked(systemctl) == [] and note is not None
    assert note.automatic and note.waiting_for == ["an agent run"]

    await asyncio.wait_for(env.svc._tasks[row.id], 30)
    assert env.svc.get(row.id).state == "awaiting_feedback"  # it ended normally
    await env.svc.discard(row.id)
    decision = await dispatcher.loop_tick()
    assert not decision.auto_start and "after Surplus has restarted by itself" in decision.reason
    assert dispatcher._backoff == {}  # the task is not held back after the restart
    with pytest.raises(PreflightError, match="own code changed"):
        await env.svc.start("demo", "T-001")
    with pytest.raises(PreflightError, match="own code changed"):
        await env.svc.start("demo", "T-001", trigger="auto", budget=20)
    await r.tick()
    assert asked(systemctl) == [ASKED]


async def test_a_reverted_change_lets_runs_start_again(env: Env, checkout: Path, systemctl: Path) -> None:
    restarter(env, checkout)
    commit(checkout, "x = 2\n")
    assert not env.svc.preflight("demo", "T-001").ok
    commit(checkout, "x = 1\n")
    env.runtime.agents.append(hello_agent())
    await env.svc.start("demo", "T-001")
    await settle(env)


async def test_waits_for_a_merge_and_a_chat_answer(env: Env, checkout: Path, systemctl: Path) -> None:
    r = restarter(env, checkout)
    commit(checkout, "x = 2\n")
    async with env.svc._merge_lock, r.chat._lock:
        await r.tick()
        assert r.waiting_for() == ["a merge", "a chat answer"] and asked(systemctl) == []
    await r.tick()
    assert asked(systemctl) == [ASKED]


async def test_nothing_new_begins_once_the_restart_is_asked_for(
    env: Env, checkout: Path, systemctl: Path
) -> None:
    r = restarter(env, checkout)
    env.runtime.agents.append(hello_agent())
    run = await run_to_end(env)
    commit(checkout, "x = 2\n")
    await r.tick()
    with pytest.raises(RunActionError, match="restarting"):
        await env.svc.merge(run.id)
    with pytest.raises(ChatBusyError, match="restarting"):
        r.chat.start("Hello?", "haiku", None)
    assert env.svc.get(run.id).state == "awaiting_feedback"


async def test_an_approved_merge_with_conflicts_waits_for_the_restart(
    env: Env, checkout: Path, systemctl: Path
) -> None:
    """The request is stored, so the new server combines the work; no run starts for it on the old code."""
    r = restarter(env, checkout)
    run = await work(env)
    (env.folder / "app.txt").write_text("mine\n")
    git(env.folder, "commit", "-qam", "mine")
    commit(checkout, "x = 2\n")
    assert (await env.svc.merge_or_fix(run.id)).resolution == MERGING
    await r.tick()
    assert asked(systemctl) == [ASKED]
    await env.svc.advance_merges()
    assert env.svc.get(run.id).resolution == MERGING and env.svc.fix_of(run.id) is None


# ---------------------------------------------------------------- the separate process


def test_new_packages_are_checked_in_their_own_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setattr(restart.shutil, "which", lambda name: f"/opt/{name}")
    direct = [sys.executable, "-P", "-m", "surplus.startcheck"]
    assert check_argv(False) == direct
    assert check_argv(True) == direct  # no unit that installs packages: the new server would not have them
    install.unit_dir().mkdir(parents=True)
    unit = install.render_unit(Path("/v/surplus"), tmp_path, "/bin", {}, uv="/opt/uv")
    (install.unit_dir() / install.UNIT_NAME).write_text(unit)
    assert check_argv(False) == direct
    assert check_argv(True)[:5] == ["/opt/uv", "run", "--isolated", "--frozen", "python"]


async def test_the_check_gives_the_last_line_and_never_hangs(tmp_path: Path) -> None:
    assert await run_check([sys.executable, "-c", "pass"], tmp_path) is None
    assert await run_check([sys.executable, "-c", "import nope"], tmp_path) == (
        "ModuleNotFoundError: No module named 'nope'"
    )
    assert "exit code 3" in (await run_check([sys.executable, "-c", "raise SystemExit(3)"], tmp_path) or "")
    assert "could not run" in (await run_check([str(tmp_path / "none")], tmp_path) or "")
    assert "longer than" in (await run_check(["sleep", "30"], tmp_path, timeout=0.1) or "")


async def test_the_real_check_finds_broken_imports_and_migrations(tmp_path: Path) -> None:
    argv = [sys.executable, "-m", "surplus.startcheck"]  # without -P the copy comes before this checkout
    package = tmp_path / "surplus"
    shutil.copytree(PACKAGE, package, ignore=shutil.ignore_patterns("static", "__pycache__"))
    assert await run_check(argv, tmp_path) is None

    versions = package / "db" / "alembic" / "versions"
    newest = max(versions.glob("0*.py"))
    twin = versions / "9999_twin.py"  # two merged runs that each added a migration
    text = newest.read_text()
    ids = [line for line in text.splitlines() if line.startswith("revision")]
    assert len(ids) == 1
    twin.write_text(text.replace(ids[0], 'revision = "9999"'))
    assert "head" in (await run_check(argv, tmp_path) or "")
    twin.unlink()

    (package / "insights.py").write_text("import a_missing_package\n")
    assert "a_missing_package" in (await run_check(argv, tmp_path) or "")


# ---------------------------------------------------------------- the API


def test_status_and_preflight_say_why_nothing_starts(
    paths: Paths, clock: FakeClock, checkout: Path, systemctl: Path
) -> None:
    app = create_app(paths, Settings(), clock, background=False, source=running(checkout))
    headers = {"Authorization": f"Bearer {load_or_create_token(paths.api_token_file)}"}
    with TestClient(app, base_url="http://127.0.0.1:8765", headers=headers) as c:
        assert c.get("/api/status").json()["restart"] is None
        commit(checkout, "x = 2\n")
        assert c.get("/api/status").json()["restart"] == {
            "service": True,
            "active_runs": 0,
            "blocks_runs": True,
            "automatic": True,
            "waiting_for": [],
            "problem": None,
        }
        assert "own code changed" in (app.state.runs.new_code() or "")
        app.state.chat.restarting = True
        r = c.post("/api/chat", json={"message": "Hi", "page": "/"})
        assert r.status_code == 409 and "restarting" in r.json()["detail"]
