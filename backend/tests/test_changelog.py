"""tools/changelog.py and docs/changelog.d/: runs must not conflict in the changelog (T-221)."""

from __future__ import annotations

import importlib.util
import shutil
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[2]
OLD = "# Changelog\n\n## Unreleased — older (T-9) · 2026-12-01\n\n- Old text.  \n\n\n## Phase 0 · 2026-11-25\n- First.\n"


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("changelog_tool", ROOT / "tools/changelog.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses look their module up
    spec.loader.exec_module(module)
    return module


tool = _load()


def _entry(title: str, day: str = "2026-12-26") -> str:
    return f"## Unreleased — {title} · {day}\n\n**Added**\n- What {title} does.\n"


@pytest.fixture
def docs(tmp_path: Path) -> Path:
    (tmp_path / "changelog.d").mkdir()
    (tmp_path / "changelog.d/README.md").write_text("How this works.\n", encoding="utf-8")
    (tmp_path / "changelog.md").write_bytes(OLD.encode())
    return tmp_path


def _add(docs: Path, name: str, text: str) -> None:
    (docs / "changelog.d" / name).write_text(text, encoding="utf-8")


def _join(docs: Path) -> str:
    tool.join(docs / "changelog.md", docs / "changelog.d")
    return (docs / "changelog.md").read_bytes().decode()


def _waiting(docs: Path) -> list[str]:
    return sorted(p.name for p in (docs / "changelog.d").iterdir())


def test_the_entries_in_this_repository_can_be_joined() -> None:
    tool.entries(ROOT / "docs/changelog.d")


def test_joins_newest_first_and_keeps_every_text(docs: Path) -> None:
    _add(docs, "T-9.md", _entry("nine"))
    _add(docs, "T-100.md", "\n" + _entry("hundred") + "\n\n")
    _add(docs, "T-100-2.md", _entry("hundred again"))
    _add(docs, "T-200.md", _entry("earlier day", "2026-12-24"))
    _add(docs, "faster-start.md", _entry("no task"))
    order = ["hundred again", "hundred", "nine", "no task"]
    new = "\n".join([*(_entry(title) for title in order), _entry("earlier day", "2026-12-24")])
    assert _join(docs) == OLD.replace("# Changelog\n\n", f"# Changelog\n\n{new}\n", 1)
    assert _waiting(docs) == ["README.md"]


def test_existing_entries_keep_their_bytes(docs: Path) -> None:
    old = OLD.replace("\n", "\r\n")
    (docs / "changelog.md").write_bytes(old.encode())
    _add(docs, "T-1.md", _entry("one"))
    assert _join(docs).endswith(old[old.index("## ") :])


def test_without_entries_nothing_changes(docs: Path) -> None:
    assert _join(docs) == OLD
    assert _waiting(docs) == ["README.md"]


def test_a_changelog_without_entries_gets_its_first(docs: Path) -> None:
    (docs / "changelog.md").write_text("# Changelog\n", encoding="utf-8")
    _add(docs, "T-1.md", _entry("one"))
    assert _join(docs) == "# Changelog\n\n" + _entry("one")


def test_an_interrupted_join_adds_nothing_twice(docs: Path) -> None:
    _add(docs, "T-1.md", _entry("one"))
    joined = _join(docs)
    _add(docs, "T-1.md", _entry("one"))  # as if the file had not been removed yet
    assert _join(docs) == joined
    assert _waiting(docs) == ["README.md"]


@pytest.mark.parametrize(
    ("name", "text"),
    [
        ("T-2.md", ""),
        ("T-2.md", "- No heading.\n"),
        ("T-2.md", "## No date (T-2)\n\n- Text.\n"),
        ("T-2.md", "## Not a day (T-2) · 2026-02-30\n\n- Text.\n"),
        ("T-2.txt", _entry("two")),
    ],
)
def test_one_wrong_file_changes_nothing(docs: Path, name: str, text: str) -> None:
    _add(docs, "T-1.md", _entry("one"))
    _add(docs, name, text)
    with pytest.raises(tool.ChangelogError, match=name):
        _join(docs)
    assert (docs / "changelog.md").read_bytes().decode() == OLD
    assert _waiting(docs) == ["README.md", "T-1.md", name]


def test_a_link_is_never_followed(docs: Path) -> None:
    (docs / "secret.md").write_text(_entry("secret"), encoding="utf-8")
    (docs / "changelog.d/T-1.md").symlink_to(docs / "secret.md")
    with pytest.raises(tool.ChangelogError, match=r"T-1\.md"):
        _join(docs)


def _git(folder: Path, *args: str) -> str:
    who = ["-c", "user.name=t", "-c", "user.email=t@t.invalid", "-c", "commit.gpgsign=false"]
    done = subprocess.run(["git", "-C", str(folder), *who, *args], check=True, capture_output=True, text=True)
    return done.stdout


@pytest.mark.skipif(shutil.which("git") is None, reason="needs git")
def test_branches_that_each_add_an_entry_merge_without_a_conflict(docs: Path) -> None:
    def branch(name: str) -> None:
        _git(docs, "switch", "-q", "-c", name, "start")

    def commit() -> None:
        _git(docs, "add", "-A")
        _git(docs, "commit", "-q", "-m", "x")

    _git(docs, "init", "-q", "-b", "main")
    commit()
    _git(docs, "tag", "start")
    for name in ("T-1", "T-2", "T-3"):
        branch(name)
        _add(docs, f"{name}.md", _entry(name))
        commit()
    branch("old-way")  # still edits the changelog itself
    direct = OLD.replace("# Changelog\n\n", f"# Changelog\n\n{_entry('old way')}\n", 1)
    (docs / "changelog.md").write_bytes(direct.encode())
    commit()

    _git(docs, "switch", "-q", "main")
    for name in ("T-1", "T-2", "old-way"):
        _git(docs, "merge", "-q", "--no-edit", name)  # a conflict would raise
    joined = _join(docs)
    commit()
    _git(docs, "merge", "-q", "--no-edit", "T-3")  # also after a join on main

    assert _waiting(docs) == ["README.md", "T-3.md"]
    assert joined.endswith(direct.removeprefix("# Changelog\n\n"))
    assert all(_entry(name) in joined for name in ("T-1", "T-2"))
