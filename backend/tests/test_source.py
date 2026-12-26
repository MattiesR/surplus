"""The running server notices that its own source files changed (T-176, ADR 0053)."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from surplus.api.app import create_app
from surplus.api.auth import load_or_create_token
from surplus.clock import FakeClock
from surplus.config import Paths, Settings
from surplus.db.models import RunRow
from surplus.source import LOCKFILE, PACKAGE, RunningSource


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    package = tmp_path / "repo" / "surplus"
    (package / "runner" / "prompts").mkdir(parents=True)
    (package / "static").mkdir()
    (package / "app.py").write_text("x = 1\n")
    (package / "runner" / "prompts" / "rules.md.j2").write_text("rules\n")
    (package / "static" / "index.html").write_text("old\n")
    (package.parent / "uv.lock").write_text("lock\n")
    return package.parent


def running(repo: Path) -> RunningSource:
    return RunningSource(repo / "surplus", repo / "uv.lock")


@pytest.mark.parametrize("file", ["surplus/app.py", "surplus/runner/prompts/rules.md.j2", "uv.lock"])
def test_changed_code_needs_a_restart_until_it_is_reverted(repo: Path, file: str) -> None:
    source = running(repo)
    assert not source.changed()
    before = (repo / file).read_text()
    (repo / file).write_text("new\n")
    assert source.changed()
    assert not running(repo).changed()  # a restarted server has the new code
    (repo / file).write_text(before)
    assert not source.changed()


def test_added_moved_and_removed_modules_count(repo: Path) -> None:
    source = running(repo)
    new = repo / "surplus" / "new.py"
    new.write_text("")
    assert source.changed()
    new.unlink()
    assert not source.changed()
    (repo / "surplus" / "app.py").rename(repo / "surplus" / "main.py")
    assert source.changed()
    (repo / "surplus" / "main.py").unlink()
    assert source.changed()


def test_files_that_work_without_a_restart_do_not_count(repo: Path) -> None:
    source = running(repo)
    (repo / "surplus" / "static" / "index.html").write_text("new\n")  # `make build`
    (repo / "surplus" / "__pycache__").mkdir()
    (repo / "surplus" / "__pycache__" / "app.cpython-312.pyc").write_bytes(b"x")
    (repo / "README.md").write_text("docs\n")
    (repo / "uv.lock").touch()  # a new date, the same content
    assert not source.changed()


def test_a_missing_lockfile_is_fine(repo: Path) -> None:
    (repo / "uv.lock").unlink()
    assert not running(repo).changed()


def test_defaults_point_at_this_checkout() -> None:
    assert (PACKAGE / "api" / "app.py").is_file()
    assert LOCKFILE.is_file()


def test_status_says_when_and_how_to_restart(
    paths: Paths, clock: FakeClock, repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("SURPLUS_SERVICE", raising=False)
    app = create_app(paths, Settings(), clock, background=False, source=running(repo))
    headers = {"Authorization": f"Bearer {load_or_create_token(paths.api_token_file)}"}
    with TestClient(app, base_url="http://127.0.0.1:8765", headers=headers) as c:
        assert c.get("/api/status").json()["restart"] is None

        (repo / "surplus" / "app.py").write_text("x = 2\n")
        note = {
            "service": False,
            "active_runs": 0,
            "blocks_runs": False,  # not committed: only a note (ADR 0061)
            "automatic": False,
            "waiting_for": [],
            "problem": None,
        }
        assert c.get("/api/status").json()["restart"] == note

        now = clock.now()
        with app.state.runs.sm.begin() as s:
            s.add(
                RunRow(
                    project_id="demo",
                    task_id="T-001",
                    task_title="Add x",
                    state="running",
                    model="opus",
                    max_turns=10,
                    created_at=now,
                    updated_at=now,
                )
            )
        monkeypatch.setenv("SURPLUS_SERVICE", "1")
        assert c.get("/api/status").json()["restart"] == {**note, "service": True, "active_runs": 1}
