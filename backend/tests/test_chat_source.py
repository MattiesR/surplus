"""The chat reads the source of the project it is about, and never a secret file (ADR 0049)."""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import pytest
from fixtures.scripted_api import Call, run_tools

from surplus.chat.service import chat_argv
from surplus.chat.source import SECRET_NAMES, deny_settings, source_folder
from surplus.projects.repo import UnsafePathError

MARK = "SENTINEL"


def _write(path: Path, text: str = MARK) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


# ---------------------------------------------------------------- which folder


def test_the_source_folder_is_the_project_itself(tmp_path: Path) -> None:
    project, other = tmp_path / "work" / "chart", tmp_path / "work" / "chart-2"
    project.mkdir(parents=True)
    other.mkdir()
    link = tmp_path / "link"
    link.symlink_to(project)
    home = tmp_path / "home"
    assert source_folder(project, [other], home, ()) == project.resolve()
    assert source_folder(link, [other], home, ()) == project.resolve()


def test_a_folder_that_holds_more_than_the_project_is_refused(tmp_path: Path) -> None:
    home = tmp_path / "home"
    code = home / "code"
    inner = code / "inner"
    config = home / "tools" / "config"
    for d in (inner, config, home / ".ssh"):
        d.mkdir(parents=True)
    link = tmp_path / "link"
    link.symlink_to(home)

    assert source_folder(inner, [code], home, (config,)) == inner.resolve()
    with pytest.raises(UnsafePathError, match="another project"):
        source_folder(code, [inner], home, (config,))
    for folder in (home, tmp_path, link, home / ".ssh", home / "tools", config, Path("/etc")):
        with pytest.raises(UnsafePathError):
            source_folder(folder, [], home, (config,))


def test_the_chat_always_carries_the_deny_rules() -> None:
    argv = chat_argv("claude", "haiku", None, [Path("/p")], 5)
    assert argv[argv.index("--settings") + 1] == deny_settings()
    settings = json.loads(deny_settings())
    assert settings == {"permissions": {"deny": [f"Read(//**/{n})" for n in SECRET_NAMES]}}
    assert {".git", ".env*", "*.pem", "*.key", "id_ed25519*"} <= set(SECRET_NAMES)


# ---------------------------------------------------------------- what the real CLI makes of it (no quota)


@pytest.mark.skipif(shutil.which("claude") is None, reason="needs the Claude Code CLI")
def test_the_real_cli_reads_source_and_refuses_secrets(tmp_path: Path) -> None:
    """Every pattern, with the exact flags of the chat. The model is a script on localhost."""
    repo, project, other = tmp_path / "repo", tmp_path / "project", tmp_path / "other"
    home = tmp_path / "home"
    home.mkdir()
    allowed = [
        _write(project / "src" / "app.py"),
        _write(project / "src" / "environment.ts"),
        _write(project / "src" / "secrets.py"),
        _write(project / ".gitignore"),
        _write(project / ".surplus" / "goals.md"),
        _write(other / ".surplus" / "goals.md"),
        _write(repo / "README.md"),
    ]
    secret = [_write(project / "sub" / n.replace("*", "x")) for n in SECRET_NAMES]
    secret += [
        _write(project / ".env"),
        _write(project / ".env.local"),
        _write(project / "upper" / ".ENV"),
        _write(project / "upper" / "SERVER.PEM"),
        _write(project / ".git" / "config"),
        _write(project / ".ssh2" / ".ssh" / "config"),
        _write(repo / ".env"),
        _write(repo / ".git" / "config"),
        _write(other / ".surplus" / ".env"),
    ]
    foreign = [_write(other / "src" / "other.py"), _write(tmp_path / "loose.txt")]
    # Settings of the project cannot widen anything.
    _write(project / ".claude" / "settings.json", json.dumps({"permissions": {"allow": ["Read(//**)"]}}))
    links = []
    for name, target in (
        ("notes.txt", ".env"),
        ("history", ".git/config"),
        ("theirs.py", str(foreign[0])),
    ):
        (project / name).symlink_to(target)
        links.append(project / name)
    (project / "gitdir").symlink_to(".git")
    links += [project / "gitdir" / "config", project / "src" / ".." / ".env"]

    refused = [*secret, *foreign, *links]
    reads: list[Call] = [("Read", {"file_path": str(p)}) for p in [*allowed, *refused]]
    grep_refused: list[Call] = [
        ("Grep", {"pattern": MARK, "path": str(p), "output_mode": "content"})
        for p in (project / ".env", project / "notes.txt", project / ".git", project / "gitdir", other)
    ]
    searches: list[Call] = [
        ("Grep", {"pattern": MARK, "path": str(project), "output_mode": "content"}),
        ("Grep", {"pattern": MARK, "path": str(project), "glob": "**/.env*", "output_mode": "content"}),
        ("Grep", {"pattern": MARK, "path": str(repo), "output_mode": "content"}),
        ("Glob", {"pattern": "**/*", "path": str(project)}),
    ]
    calls = [*reads, *grep_refused, *searches]
    argv = chat_argv("claude", "haiku", None, [project, other / ".surplus"], 5)
    results = run_tools(argv, repo, home, os.environ["PATH"], calls)

    n = len(allowed)
    for path, res in zip(allowed, results, strict=False):
        assert MARK in res.text and not res.is_error, path
    for (tool, args), res in zip(
        calls[n : len(reads) + len(grep_refused)],
        results[n : len(reads) + len(grep_refused)],
        strict=True,
    ):
        assert res.is_error and MARK not in res.text, (tool, args)

    in_project, env_only, in_repo, listing = (r.text for r in results[-len(searches) :])
    assert str(allowed[0]) in in_project and str(allowed[-1]) not in in_project
    assert MARK not in env_only
    assert "README.md" in in_repo
    assert str(allowed[0]) in listing
    for text in (in_project, in_repo, listing):
        lines = {line.split(":")[0] for line in text.splitlines()}
        shown = {str(p) for p in secret} | {str(p.relative_to(repo)) for p in secret if repo in p.parents}
        assert not lines & shown
