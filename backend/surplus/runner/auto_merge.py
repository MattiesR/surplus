"""When Surplus may merge a finished run by itself (ADR 0067) — pure."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

AFTER_CHECKS = 20  # runs a checker has tried, over all projects, before its verdict is trusted with this

# Programs on this computer act on these without being asked: Claude Code, editors, direnv, git and GitHub.
_ACTS_ON_HOST = re.compile(
    r"(^|/)(\.claude|\.vscode|\.idea|\.cursor|\.devcontainer|\.husky|\.githooks|\.github)/"
    r"|(^|/)(CLAUDE(\.local)?\.md|AGENTS\.md|\.mcp\.json|\.envrc|\.gitattributes|\.gitmodules"
    r"|\.pre-commit-config\.yaml)$",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class Finished:
    check: str | None  # `report.Check.status`
    tests: str | None
    questions: int
    checked_runs: int
    own_source: bool  # Surplus itself: merged code runs outside the sandbox
    base_moved: bool  # the project's branch is no longer what the run started from
    files: Sequence[str]


def why_not(run: Finished) -> str | None:
    """Why the user has to look at this run first, or None when Surplus may merge it."""
    if run.check != "ready":
        return "the checker did not find it ready"
    if run.tests != "pass":
        return "there is no test run that passed"
    if run.questions:
        return "it asks you something"
    if run.own_source:
        return "this is Surplus's own code, which runs outside the sandbox"
    if run.checked_runs < AFTER_CHECKS:
        return f"only {run.checked_runs} of the first {AFTER_CHECKS} runs have been checked"
    if run.base_moved:
        return "the project changed since the run started, so this exact combination was never tested"
    if acts := [f for f in run.files if _ACTS_ON_HOST.search(f)]:
        return f"it changes files that programs on your computer act on: {', '.join(acts[:5])}"
    return None
