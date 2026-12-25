"""Build output stays out of git: tracked, it changes with every check and conflicts in every merge (T-203)."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def _git(*args: str) -> str:
    return subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, text=True, check=True).stdout


@pytest.mark.skipif(
    not (ROOT / ".git").exists() or shutil.which("git") is None,
    reason="not a git checkout (a downloaded copy)",
)
def test_no_ignored_file_is_tracked() -> None:
    # Only the repository's own .gitignore counts, not the global one of whoever runs this.
    tracked = _git("ls-files", "--cached", "--ignored", "--exclude-per-directory=.gitignore")
    assert tracked.splitlines() == []


def test_typescript_build_info_is_ignored() -> None:
    # `tsc -b` writes this file next to frontend/tsconfig.json, also with --noEmit.
    assert "*.tsbuildinfo" in (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
