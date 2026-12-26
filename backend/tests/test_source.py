"""The running server notices that its own source files changed (T-176, ADR 0053)."""

from __future__ import annotations

import json
from hashlib import sha256
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from surplus.api.app import create_app
from surplus.api.auth import load_or_create_token
from surplus.clock import FakeClock
from surplus.config import Paths, Settings
from surplus.db.models import RunRow
from surplus.source import BUILT_FROM, FRONTEND, LOCKFILE, PACKAGE, BuiltPages, RunningSource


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


@pytest.fixture
def frontend(repo: Path) -> Path:
    folder = repo / "frontend"
    for name in ("index.html", "package-lock.json", "public/sw.js", "src/App.tsx", "src/App.test.tsx"):
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text(f"{name}\n")
    build(repo)
    return folder


def build(repo: Path) -> None:
    """What `make build` leaves in `static/`."""
    names = ("index.html", "package-lock.json", "public/sw.js", "src/App.tsx")
    hashes = {n: sha256((repo / "frontend" / n).read_bytes()).hexdigest() for n in names}
    (repo / "surplus" / "static" / BUILT_FROM).write_text(json.dumps(hashes))


def built(repo: Path) -> BuiltPages:
    return BuiltPages(repo / "frontend", repo / "surplus" / "static")


@pytest.mark.parametrize("file", ["src/App.tsx", "index.html", "package-lock.json", "public/sw.js"])
def test_changed_pages_need_a_build_until_it_is_done_or_reverted(
    repo: Path, frontend: Path, file: str
) -> None:
    pages = built(repo)
    assert pages.changed() == set()
    before = (frontend / file).read_text()
    (frontend / file).write_text("new\n")
    assert pages.changed() == {file}
    (frontend / file).write_text(before)
    assert pages.changed() == set()
    (frontend / file).write_text("new\n")
    build(repo)
    assert pages.changed() == set()


def test_removed_files_and_new_public_files_need_a_build(repo: Path, frontend: Path) -> None:
    (frontend / "src" / "App.tsx").unlink()
    (frontend / "public" / "icon.png").write_bytes(b"x")
    assert built(repo).changed() == {"src/App.tsx", "public/icon.png"}


def test_files_that_are_not_in_the_pages_do_not_count(repo: Path, frontend: Path) -> None:
    (frontend / "src" / "App.test.tsx").write_text("new\n")
    (frontend / "src" / "unused.ts").write_text("new\n")
    (frontend / "src" / "App.tsx").touch()  # a new date, the same content
    assert built(repo).changed() == set()


@pytest.mark.parametrize("record", [None, "", "[1]"])
def test_pages_without_a_readable_record_need_a_build(repo: Path, frontend: Path, record: str | None) -> None:
    path = repo / "surplus" / "static" / BUILT_FROM
    path.unlink()
    if record is not None:
        path.write_text(record)
    assert "package-lock.json" in built(repo).changed()


def test_nothing_to_compare_is_fine(repo: Path, frontend: Path) -> None:
    (frontend / "src" / "App.tsx").write_text("new\n")
    assert (
        BuiltPages(repo / "gone", repo / "surplus" / "static").changed() == set()
    )  # installed without sources
    (repo / "surplus" / "static" / "index.html").unlink()  # never built, or `make build` is running
    assert built(repo).changed() == set()


def test_the_build_writes_the_record_this_module_reads() -> None:
    plugin = (FRONTEND / "build" / "builtFrom.ts").read_text()
    assert f'BUILT_FROM = "{BUILT_FROM}"' in plugin
    assert "builtFrom()" in (FRONTEND / "vite.config.ts").read_text()


def test_status_says_when_the_pages_need_a_build(
    paths: Paths, clock: FakeClock, repo: Path, frontend: Path
) -> None:
    app = create_app(paths, Settings(), clock, background=False, source=running(repo), pages=built(repo))
    headers = {"Authorization": f"Bearer {load_or_create_token(paths.api_token_file)}"}
    with TestClient(app, base_url="http://127.0.0.1:8765", headers=headers) as c:
        assert c.get("/api/status").json()["rebuild"] is None
        (frontend / "src" / "App.tsx").write_text("new\n")
        body = c.get("/api/status").json()
        assert body["rebuild"] == {"install": False}
        assert body["restart"] is None  # the server itself is up to date
        (frontend / "package-lock.json").write_text("new\n")
        assert c.get("/api/status").json()["rebuild"] == {"install": True}
