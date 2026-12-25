"""Recorded CLI output is public once Surplus is: no real ids, paths, tokens or instruction text (see fixtures/README.md)."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from conftest import FIXTURES

RECORDED = sorted(p for p in FIXTURES.glob("*/*") if p.suffix in (".json", ".jsonl"))
UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
MADE_UP_UUID = re.compile(r"00000000-0000-4000-8000-0{9}[0-9a-f]{3}|11111111-2222-4333-8444-555555555555")
REAL = {
    # A name such as msg_lifecycle_v1 is a feature in the CLI's `capabilities` list, not a message id.
    "API id": re.compile(r"\b(?:msg|req|toolu)_(?!example\d{4}\b|[a-z_]+_v\d+\b)\w+"),
    "hash": re.compile(r"\b(?!0{56})[0-9a-f]{64}\b"),
    "home folder": re.compile(r"/(?:home|Users|mnt|media)/"),
    "token": re.compile(r"sk-ant-"),
    "kernel version": re.compile(r"Linux [1-9]"),
    "instruction text": re.compile(
        r"You are (?:powered by|a Claude agent)|You have been invoked|tokens left"
    ),
}


def real_values(text: str) -> list[str]:
    found = [f"id: {u}" for u in UUID.findall(text) if not MADE_UP_UUID.fullmatch(u)]
    return found + [f"{kind}: {m.group()}" for kind, rx in REAL.items() for m in rx.finditer(text)]


@pytest.mark.parametrize("path", RECORDED, ids=lambda p: f"{p.parent.name}/{p.name}")
def test_recorded_output_holds_no_real_values(path: Path) -> None:
    assert real_values(path.read_text()) == []


def test_the_check_sees_real_values() -> None:
    assert len(RECORDED) >= 6
    for text in (
        '"session_id": "9b2f6c1e-3d4a-4f5b-8c7d-0123456789ab"',
        '"id": "msg_01AbCdEfGhIjKlMnOpQrStUv"',
        '"id": "msg_lifecycle_v1AbCdEfGh"',
        '"hash": "' + "3f" * 32 + '"',
        '"cwd": "/home/me/project"',
        "OS Version: Linux 6.1.0-1-generic",
        "You are powered by the model named X.",
    ):
        assert len(real_values(text)) == 1, text
