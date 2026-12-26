"""Suggesting which tasks wait for which (ADR 0069)."""

from __future__ import annotations

import json

import pytest

from surplus.projects import backlog as bl
from surplus.projects.order import OrderError, build_prompt, parse_reply

DOC = bl.parse(
    "- [ ] T-001 (P1) Parser — acceptance: reads a file\n"
    "- [ ] T-002 (P1, after T-001) Command\n"
    "- [ ] T-003 (P2, proposed) Export\n"
    "- [x] T-004 (P2) Finished\n"
    "- [ ] T-005 (P2) Release\n"
)


def reply(*links: tuple[str, str], duplicates: object = ()) -> str:
    entries = [{"task": a, "after": b, "why": " two\nlines "} for a, b in links]
    return "Sure:\n" + json.dumps({"links": entries, "duplicates": duplicates})


def test_the_question_has_the_open_tasks_only() -> None:
    text = build_prompt(DOC)
    assert "- T-001 (P1) Parser — acceptance: reads a file" in text
    assert "- T-002 (P1, after T-001) Command" in text and "- T-003 (P2, proposed) Export" in text
    assert "Finished" not in text


def test_only_links_that_can_be_stored_are_kept() -> None:
    found = parse_reply(
        reply(
            ("T-005", "T-002"),
            ("T-005", "T-002"),  # twice
            ("T-002", "T-001"),  # there already
            ("T-001", "T-005"),  # a circle: 5 waits for 2, 2 for 1
            ("T-001", "T-001"),
            ("T-005", "T-003"),  # accepted work must not wait for a proposal
            ("T-003", "T-005"),
            ("T-005", "T-004"),  # done
            ("T-009", "T-001"),
        ),
        DOC,
    )
    assert [(x.task, x.after, x.why) for x in found.links] == [
        ("T-005", "T-002", "two lines"),
        ("T-003", "T-005", "two lines"),
    ]
    assert DOC.get("T-005").after == []  # only a suggestion


def test_duplicates_name_two_open_tasks() -> None:
    dups = [
        {"task": "T-005", "same_as": "T-003", "why": "same"},
        {"task": "T-003", "same_as": "T-005"},
        {"task": "T-004", "same_as": "T-001"},
        "nonsense",
    ]
    found = parse_reply(reply(duplicates=dups), DOC)
    assert [(d.task, d.same_as) for d in found.duplicates] == [("T-005", "T-003")]


@pytest.mark.parametrize("text", ["I cannot do that.", "{broken}", "[1]"])
def test_an_unreadable_answer_is_an_error(text: str) -> None:
    with pytest.raises(OrderError):
        parse_reply(text, DOC)
