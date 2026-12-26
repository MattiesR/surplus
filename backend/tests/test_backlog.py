from __future__ import annotations

import random

import pytest
from hypothesis import given
from hypothesis import strategies as st

from surplus.projects import backlog as bl

SAMPLE = """# Backlog

Some prose the user wrote.

- [ ] T-007 (P1, ~S) Add CSV export — acceptance: exports every row
  - note: use the stdlib csv module
- [x] T-003 (P2) Set up CI
- [ ] T-012 (P3, ~M, proposed) Dark mode

## Later
- [ ] T-020 (P0, ~L, blocked) Rewrite the parser — acceptance: all fixtures pass
"""


def test_parse_fields() -> None:
    doc = bl.parse(SAMPLE)
    items = {i.id: i for i in doc.items}
    t7 = items["T-007"]
    assert (t7.priority, t7.size, t7.done, t7.acceptance) == (1, bl.Size.S, False, "exports every row")
    assert t7.notes == ["  - note: use the stdlib csv module"]
    assert items["T-003"].done and items["T-003"].size is None and items["T-003"].acceptance is None
    assert items["T-012"].proposed
    assert items["T-020"].flags == ["blocked"]


def test_round_trip_is_byte_identical() -> None:
    assert bl.parse(SAMPLE).render() == SAMPLE
    for text in ("", "\n", "# Backlog", bl.NEW_BACKLOG, "- [ ] T-001 (P1) x"):
        assert bl.parse(text).render() == text


@pytest.mark.parametrize(
    ("line", "msg"),
    [
        ("- [ ] T-1 (P1) too short id", "does not match"),
        ("- [X] T-001 (P1) capital X", "does not match"),
        ("- [ ]  T-001 (P1) double space", "does not match"),
        ("- [ ] T-001 (P9) bad priority", "does not match"),
        ("- [ ] T-001 (P1, ~XL) bad size", "does not match"),
        ("- [ ] T-001 (P1, urgent) unknown flag", "unknown flag"),
        ("- [ ] T-001 (P1) trailing space ", "trailing whitespace"),
        ("- [ ] T-001 (P1) x — acceptance: ", "trailing whitespace"),
        ("- [ ] T-001 (P1) x — acceptance:", "malformed acceptance"),
    ],
)
def test_strict_errors(line: str, msg: str) -> None:
    with pytest.raises(bl.BacklogError) as exc:
        bl.parse(f"# Backlog\n\n{line}\n")
    assert exc.value.line == 3
    assert msg in exc.value.message


def test_duplicate_ids_rejected() -> None:
    with pytest.raises(bl.BacklogError, match="duplicate"):
        bl.parse("- [ ] T-001 (P1) a\n- [ ] T-001 (P1) b\n")


def test_add_assigns_next_id_after_last_item() -> None:
    doc = bl.parse(SAMPLE)
    item = doc.add(bl.BacklogItem(id=doc.next_id(), title="New thing", priority=2, size=bl.Size.M))
    assert item.id == "T-021"
    out = doc.render()
    assert out.endswith(
        "- [ ] T-020 (P0, ~L, blocked) Rewrite the parser — acceptance: all fixtures pass\n"
        "- [ ] T-021 (P2, ~M) New thing\n"
    )
    assert bl.parse(out).render() == out


def test_add_to_empty_backlog() -> None:
    doc = bl.parse(bl.NEW_BACKLOG)
    doc.add(bl.BacklogItem(id=doc.next_id(), title="First", priority=1))
    assert doc.render() == bl.NEW_BACKLOG + "\n- [ ] T-001 (P1) First\n"


def test_reorder_moves_items_with_notes_and_keeps_other_lines() -> None:
    doc = bl.parse(SAMPLE)
    doc.reorder(["T-020", "T-003", "T-012", "T-007"])
    out = doc.render()
    assert [i.id for i in bl.parse(out).items] == ["T-020", "T-003", "T-012", "T-007"]
    assert "## Later\n- [ ] T-007 (P1, ~S) Add CSV export — acceptance: exports every row\n  - note:" in out
    assert out.startswith("# Backlog\n\nSome prose the user wrote.\n\n- [ ] T-020")
    with pytest.raises(ValueError, match="exactly"):
        doc.reorder(["T-020"])


def test_item_validation() -> None:
    with pytest.raises(ValueError, match="single line"):
        bl.BacklogItem(id="T-001", title="a\nb").validate()
    with pytest.raises(ValueError, match="separator"):
        bl.BacklogItem(id="T-001", title="x — acceptance: y").validate()


AFTER = """# Backlog
- [x] T-001 (P1) Base
- [ ] T-002 (P2, ~S, blocked, after T-001, T-003) Both — acceptance: it works
- [ ] T-003 (P2, after T-001) One
"""


def test_after_is_parsed_and_round_trips() -> None:
    doc = bl.parse(AFTER)
    assert [i.after for i in doc.items] == [[], ["T-001", "T-003"], ["T-001"]]
    assert doc.get("T-002").flags == ["blocked"]
    assert doc.render() == AFTER


@pytest.mark.parametrize(
    ("lines", "line", "msg"),
    [
        (["(P1, after T-009) a"], 1, "T-001 waits for T-009, but there is no task T-009"),
        (["(P1) a", "(P1, after T-002) b"], 2, "T-002 cannot wait for itself"),
        (["(P1) a", "(P1, after T-001, T-001) b"], 2, "same task twice"),
        (
            ["(P1) a", "(P1, after T-004) b", "(P1, after T-002) c", "(P1, after T-003) d"],
            2,
            "in a circle: T-002 → T-004 → T-003 → T-002",
        ),
        (["(P1) a", "(P1, after T-001, blocked) b"], 2, "comes last between the brackets"),
        (["(P1) a", "(P1, after T-1) b"], 2, "comes last between the brackets"),
        (["(P1) a", "(P1, after) b"], 2, "comes last between the brackets"),
    ],
)
def test_impossible_dependencies_are_errors_with_their_line(lines: list[str], line: int, msg: str) -> None:
    text = "\n".join(f"- [ ] T-{n:03d} {rest}" for n, rest in enumerate(lines, start=1))
    with pytest.raises(bl.BacklogError) as exc:
        bl.parse(text)
    assert exc.value.line == line and msg in exc.value.message


def test_a_long_chain_and_shared_dependencies_are_no_circle() -> None:
    chain = [f"- [ ] T-{n:03d} (P2, after T-{n + 1:03d}) x" for n in range(1, 3000)]
    bl.parse("\n".join([*chain, "- [ ] T-3000 (P2) end"]))
    bl.parse(
        "- [ ] T-001 (P2, after T-002, T-003) a\n- [ ] T-002 (P2, after T-004) b\n"
        "- [ ] T-003 (P2, after T-004) c\n- [ ] T-004 (P2) d\n"
    )


def test_waits_for_is_met_once_the_work_is_done_and_merged() -> None:
    doc = bl.parse(AFTER)
    both = doc.get("T-002")
    assert doc.waits_for(both, (), ()) == bl.Waits(open=("T-003",))
    doc.get("T-003").done = True
    assert not doc.waits_for(both, (), ())
    # Ticked off by a run whose work is not in the project yet.
    assert doc.waits_for(both, (), {"T-003"}) == bl.Waits(review=("T-003",))
    assert doc.waits_for(both, {"T-001"}, {"T-001", "T-003"}) == bl.Waits(("T-001",), ("T-003",))


def test_remove_protects_open_tasks_that_wait() -> None:
    doc = bl.parse(AFTER)
    with pytest.raises(ValueError, match="T-002 waits for T-003"):
        doc.remove("T-003")
    assert doc.render() == AFTER
    doc.remove("T-003", "T-002")  # together is fine
    doc = bl.parse(AFTER.replace("[ ]", "[x]"))
    doc.remove("T-001")  # finished tasks forget it
    assert "T-001" not in doc.render() and bl.parse(doc.render()).get("T-002").after == ["T-003"]


titles = (
    st.text(
        alphabet=st.characters(blacklist_categories=("Cs", "Cc", "Zl", "Zp"), blacklist_characters="\n\r  "),
        min_size=1,
        max_size=30,
    )
    .map(lambda s: " ".join(s.split()))
    .filter(lambda s: s and "— acceptance:" not in s)
)

items = st.builds(
    bl.BacklogItem,
    id=st.just("T-000"),
    title=titles,
    priority=st.integers(0, 3),
    size=st.one_of(st.none(), st.sampled_from(list(bl.Size))),
    done=st.booleans(),
    acceptance=st.one_of(st.none(), titles),
    flags=st.lists(st.sampled_from(sorted(bl.FLAGS)), unique=True),
)


@given(
    st.lists(items, max_size=8),
    st.lists(st.sampled_from(["", "# Heading", "prose line", "- plain bullet"])),
    st.randoms(use_true_random=False),
)
def test_rendered_backlogs_round_trip(
    generated: list[bl.BacklogItem], extra: list[str], rnd: random.Random
) -> None:
    doc = bl.parse("# Backlog\n")
    for line in extra:
        doc.blocks.append(line)
    for item in generated:
        item.id = doc.next_id()
        item.after = [i.id for i in doc.items if rnd.random() < 0.3]  # earlier tasks only: no circle
        doc.add(item)
    text = doc.render()
    parsed = bl.parse(text)
    assert parsed.render() == text
    assert [(i.id, i.title, i.acceptance, i.flags, i.after) for i in parsed.items] == [
        (i.id, i.title, i.acceptance, i.flags, i.after) for i in generated
    ]
