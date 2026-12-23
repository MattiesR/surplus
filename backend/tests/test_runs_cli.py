# ruff: noqa: F811 - the run fixtures (`env`) are imported from test_runner_service
"""`surplus runs list|show|merge|discard`: review from the terminal with the dashboard's checks."""

from __future__ import annotations

import asyncio

import pytest
from test_runner_service import Env, env, git_identity, hello_agent, run_to_end  # noqa: F401 - fixtures
from typer.testing import CliRunner

from surplus.cli import app
from surplus.config import Paths


@pytest.fixture
def cli_env(env: Env, paths: Paths, monkeypatch: pytest.MonkeyPatch) -> Env:
    monkeypatch.setenv("SURPLUS_DATA_DIR", str(paths.data_dir))
    monkeypatch.setenv("SURPLUS_CONFIG_DIR", str(paths.config_dir))
    monkeypatch.setenv("SURPLUS_PROJECTS_ROOT", str(env.folder.parent))
    return env


def test_list_show_and_merge(cli_env: Env) -> None:
    cli_env.runtime.agents.append(hello_agent())
    asyncio.run(run_to_end(cli_env))  # the CLI runs its own event loop, so this test has none
    run = CliRunner()
    out = run.invoke(app, ["runs", "list", "--waiting"]).output
    assert "r1" in out and "awaiting_feedback" in out and "T-001" in out
    out = run.invoke(app, ["runs", "show", "1", "--diff"]).output
    assert "r1 · demo · T-001 Say hello" in out and "+hello" in out
    cli_env.svc.rate(1, "good")
    assert "good" in run.invoke(app, ["runs", "list"]).output
    assert "rated good" in run.invoke(app, ["runs", "show", "1"]).output
    assert run.invoke(app, ["runs", "show", "99"]).exit_code != 0
    res = run.invoke(app, ["runs", "merge", "1"])
    assert res.exit_code == 0, res.output
    assert cli_env.svc.get(1).resolution == "merged" and (cli_env.folder / "hello.txt").exists()
    res = run.invoke(app, ["runs", "merge", "1"])
    assert res.exit_code == 1 and "not merged" in res.output
    assert "No run waits for review." in run.invoke(app, ["runs", "list", "--waiting"]).output


def test_discard_asks_first(cli_env: Env) -> None:
    cli_env.runtime.agents.append(hello_agent())
    asyncio.run(run_to_end(cli_env))
    run = CliRunner()
    res = run.invoke(app, ["runs", "discard", "1"], input="n\n")
    assert res.exit_code != 0 and cli_env.svc.get(1).state == "awaiting_feedback"
    res = run.invoke(app, ["runs", "discard", "1", "--yes"])
    assert res.exit_code == 0 and cli_env.svc.get(1).resolution == "discarded"
