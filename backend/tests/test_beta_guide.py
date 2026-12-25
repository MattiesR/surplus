"""docs/beta.md: testers have nothing but this guide, so every command in it must exist (T-146)."""

from __future__ import annotations

import re
import shlex
from pathlib import Path

import pytest
import typer
import typer.core
import typer.main

from surplus.cli import app

ROOT = Path(__file__).resolve().parents[2]
GUIDE = (ROOT / "docs/beta.md").read_text(encoding="utf-8")
FENCE = re.compile(r"^ *```(\w*)\n(.*?)^ *```$", re.M | re.S)


def _commands(text: str) -> list[list[str]]:
    """Every line of a bash block and every inline code span, as words without VAR=value prefixes."""
    lines = [ln for lang, body in FENCE.findall(text) if lang == "bash" for ln in body.splitlines()]
    lines += re.findall(r"`([^`\n]+)`", FENCE.sub("", text))
    out = []
    for line in lines:
        words = shlex.split(line, comments=True)
        while words and re.match(r"[A-Z_]+=", words[0]):
            words.pop(0)
        if words:
            out.append(words)
    return out


COMMANDS = _commands(GUIDE)
SURPLUS = sorted(
    {shlex.join(w[3:]) for w in COMMANDS if w[:3] == ["uv", "run", "surplus"] and w[3:] not in ([], ["…"])}
)


# Typer brings its own copy of Click, so its exception and command types are reached through Typer.
USAGE_ERROR = typer.BadParameter.__mro__[1]


def _parse(args: list[str]) -> None:
    """Let the real CLI parse a command line, options and arguments included, without running it."""
    cmd = typer.main.get_command(app)
    while isinstance(cmd, typer.core.TyperGroup):
        sub = cmd.commands.get(args[0]) if args else None
        if sub is None:
            raise typer.BadParameter(f"no such command: {shlex.join(args)}")
        cmd, args = sub, args[1:]
    cmd.make_context(cmd.name, list(args))


@pytest.mark.parametrize("line", SURPLUS)
def test_surplus_command_exists(line: str) -> None:
    _parse(shlex.split(line))


@pytest.mark.parametrize("line", ["nonsense", "runs nonsense", "runs", "auto on --nonsense", "parallel 9"])
def test_the_check_notices_a_wrong_command(line: str) -> None:
    with pytest.raises(USAGE_ERROR):
        _parse(shlex.split(line))


def test_surplus_is_always_called_through_uv() -> None:
    """`make install` puts no `surplus` on PATH, so a bare one fails for a tester."""
    bare = [shlex.join(w) for w in COMMANDS if w[0] == "surplus" and w[1:] != ["…"]]
    assert bare == []


def test_make_targets_exist() -> None:
    targets = set(re.findall(r"^([\w-]+):", (ROOT / "Makefile").read_text(encoding="utf-8"), re.M))
    used = {w[1] for w in COMMANDS if w[0] == "make" and len(w) > 1}
    assert used
    assert used <= targets


def test_the_steps_a_tester_needs_are_there() -> None:
    needed = {"doctor", "install", "app", "pause until-resume", "resume", "uninstall", "reset-message off"}
    assert needed <= set(SURPLUS)


def test_links_lead_somewhere() -> None:
    headings = re.findall(r"^#+ (.+)$", FENCE.sub("", GUIDE), re.M)
    anchors = {re.sub(r"[^\w\- ]", "", h.lower()).replace(" ", "-") for h in headings}
    for target in re.findall(r"\]\(([^)]+)\)", GUIDE):
        if target.startswith("#"):
            assert target[1:] in anchors, target
        elif not target.startswith("https://"):
            assert (ROOT / "docs" / target).is_file(), target
