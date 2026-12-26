"""backlog.md — strict parser and serialiser with byte-identical round trips (plan §4.1).

Item grammar (one line, canonical spacing, no trailing whitespace):

    - [ ] T-007 (P1, ~S) Add CSV export — acceptance: exports every row
    - [x] T-003 (P2) Set up CI
    - [ ] T-012 (P3, ~M, proposed) Dark mode
    - [ ] T-013 (P2, ~S, after T-007, T-012) Document the export

    status   "[ ]" open | "[x]" done
    id       T-<digits>, unique in the file
    meta     (P0..P3[, ~S|~M|~L][, flag]*[, after T-<digits>[, T-<digits>]*])   flags: proposed, blocked
    title    free text, must not contain " — acceptance: "
    accept.  optional, after " — acceptance: "

Lines indented by two spaces directly under an item are its notes. Every other line (headings, prose, blank
lines) is kept verbatim. A line that starts with "- [" but does not match the grammar is an error with its
line number, so a typo is reported instead of silently dropped.

"after" names the tasks this one depends on (ADR 0060); it always comes last between the brackets. Automatic
runs leave the task alone until all of those are finished. Each must be a task in the same file, and a task
can never end up waiting for itself: both are errors with their line number too.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterable
from dataclasses import dataclass, field
from enum import StrEnum

ACCEPT_SEP = " — acceptance: "
FLAGS = frozenset({"proposed", "blocked"})

_ITEM_RE = re.compile(
    r"^- \[(?P<done>[ x])\] (?P<id>T-\d{3,}) "
    r"\((?P<prio>P[0-3])(?:, ~(?P<size>[SML]))?(?P<flags>(?:, [a-z]+)*)"
    r"(?:, after (?P<after>T-\d{3,}(?:, T-\d{3,})*))?\) "
    r"(?P<rest>\S.*)$"
)
_ID_RE = re.compile(r"^T-(\d{3,})$")
_AFTER_RE = re.compile(r"^- \[[ x]\] T-\d{3,} \([^)]*\bafter\b")  # meant as a dependency, but written wrong
MAX_AFTER = 20


class Size(StrEnum):
    S = "S"
    M = "M"
    L = "L"


class BacklogError(ValueError):
    def __init__(self, line: int, message: str) -> None:
        self.line = line
        self.message = message
        super().__init__(f"line {line}: {message}")


@dataclass
class BacklogItem:
    id: str
    title: str
    priority: int = 2
    size: Size | None = None
    done: bool = False
    acceptance: str | None = None
    flags: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)  # raw note lines, including their indentation
    after: list[str] = field(default_factory=list)  # ids of the tasks it depends on

    @property
    def proposed(self) -> bool:
        return "proposed" in self.flags

    @property
    def number(self) -> int:
        m = _ID_RE.match(self.id)
        return int(m.group(1)) if m else 0

    def validate(self) -> None:
        if not _ID_RE.match(self.id):
            raise ValueError(f"bad task id {self.id!r}")
        if not 0 <= self.priority <= 3:
            raise ValueError("priority must be 0..3")
        for text, what in ((self.title, "title"), (self.acceptance or "", "acceptance")):
            if "\n" in text or "\r" in text:
                raise ValueError(f"{what} must be a single line")
            if text != text.strip():
                raise ValueError(f"{what} has leading or trailing whitespace")
        if not self.title:
            raise ValueError("title is empty")
        if ACCEPT_SEP in self.title or ACCEPT_SEP.strip() in self.title:
            raise ValueError("title must not contain the acceptance separator")
        if ACCEPT_SEP.strip() in (self.acceptance or ""):
            raise ValueError("acceptance must not contain the acceptance separator")
        if self.acceptance is not None and not self.acceptance:
            raise ValueError("acceptance is empty; use None")
        unknown = set(self.flags) - FLAGS
        if unknown:
            raise ValueError(f"unknown flags {sorted(unknown)}")
        self.validate_after()
        for note in self.notes:
            if not note.startswith("  "):
                raise ValueError("notes must be indented by two spaces")

    def validate_after(self) -> None:
        for ref in self.after:
            if not _ID_RE.match(ref):
                raise ValueError(f"{self.id} cannot wait for {ref!r}: that is not a task id")
        if len(set(self.after)) != len(self.after):
            raise ValueError(f"{self.id} names the same task twice after 'after'")
        if len(self.after) > MAX_AFTER:
            raise ValueError(f"a task can wait for at most {MAX_AFTER} others")

    def render(self) -> list[str]:
        meta = [f"P{self.priority}"]
        if self.size is not None:
            meta.append(f"~{self.size.value}")
        meta.extend(self.flags)
        if self.after:
            meta.append(f"after {', '.join(self.after)}")
        line = f"- [{'x' if self.done else ' '}] {self.id} ({', '.join(meta)}) {self.title}"
        if self.acceptance is not None:
            line += ACCEPT_SEP + self.acceptance
        return [line, *self.notes]


@dataclass(frozen=True)
class Waits:
    """What a task still waits for; empty (false) when all its dependencies are finished."""

    open: tuple[str, ...] = ()  # not done, or an agent still works on it
    review: tuple[str, ...] = ()  # done by an agent, but a run of it waits for merge or discard

    def __bool__(self) -> bool:
        return bool(self.open or self.review)


class DependencyError(ValueError):
    """Dependencies that can never be met: an unknown task, or a circle."""

    def __init__(self, item_id: str, message: str) -> None:
        self.item_id = item_id
        super().__init__(message)


@dataclass
class Backlog:
    """Lines in file order: plain strings are kept verbatim, items are re-rendered from their fields."""

    blocks: list[str | BacklogItem]
    final_newline: bool = True
    used_number: int = 0  # the highest number something outside this file still uses

    @property
    def items(self) -> list[BacklogItem]:
        return [b for b in self.blocks if isinstance(b, BacklogItem)]

    def get(self, item_id: str) -> BacklogItem:
        for item in self.items:
            if item.id == item_id:
                return item
        raise KeyError(item_id)

    def next_id(self) -> str:
        return f"T-{max([self.used_number, *(i.number for i in self.items)]) + 1:03d}"

    def add(self, item: BacklogItem) -> BacklogItem:
        item.validate()
        if any(i.id == item.id for i in self.items):
            raise ValueError(f"duplicate id {item.id}")
        # Insert after the last item, or at the end of the file when there are none yet.
        last = max((n for n, b in enumerate(self.blocks) if isinstance(b, BacklogItem)), default=None)
        if last is None:
            while self.blocks and self.blocks[-1] == "":
                self.blocks.pop()
            if self.blocks:
                self.blocks.append("")
            self.blocks.append(item)
        else:
            self.blocks.insert(last + 1, item)
        return item

    def remove(self, *item_ids: str) -> None:
        """Remove tasks. Refused while an open task that stays depends on one; finished ones forget it."""
        gone = [self.get(i) for i in item_ids]
        stay = [i for i in self.items if i.id not in item_ids]
        for item in stay:
            if not item.done and (needed := [i for i in item.after if i in item_ids]):
                raise ValueError(
                    f"{item.id} waits for {', '.join(needed)}: change what {item.id} waits for first"
                )
        for item in stay:
            item.after = [i for i in item.after if i not in item_ids]
        for item in gone:
            self.blocks.remove(item)

    def check_dependencies(self) -> None:
        """Raise `DependencyError` for the first task whose dependencies can never be met."""
        after = {i.id: i.after for i in self.items}
        for item_id, refs in after.items():
            for ref in refs:
                if ref == item_id:
                    raise DependencyError(item_id, f"{item_id} cannot wait for itself")
                if ref not in after:
                    raise DependencyError(item_id, f"{item_id} waits for {ref}, but there is no task {ref}")
        finished: set[str] = set()
        for start in after:
            path: list[str] = []  # the tasks from `start` to here, each waiting for the next
            stack = [iter([start])]
            while stack:
                ref = next(stack[-1], "")
                if not ref:
                    stack.pop()
                    if path:
                        finished.add(path.pop())
                elif ref in path:
                    circle = [*path[path.index(ref) :], ref]
                    raise DependencyError(ref, f"tasks wait for each other in a circle: {' → '.join(circle)}")
                elif ref not in finished:
                    path.append(ref)
                    stack.append(iter(after[ref]))

    def waits_for(self, item: BacklogItem, working: Collection[str], to_review: Collection[str]) -> Waits:
        """What `item` still waits for. `working` and `to_review` are the tasks with an unfinished run or one
        that waits for the user: a task is ticked off when its tests pass, before its work is merged."""
        open_, review = [], []
        for ref in item.after:
            if not self.get(ref).done or ref in working:
                open_.append(ref)
            elif ref in to_review:
                review.append(ref)
        return Waits(tuple(open_), tuple(review))

    def reorder(self, ids: Iterable[str]) -> None:
        """Put the items in the given order. Items keep the slots items had; other lines do not move."""
        order = list(ids)
        current = self.items
        if sorted(order) != sorted(i.id for i in current) or len(set(order)) != len(order):
            raise ValueError("reorder needs exactly the existing ids, each once")
        by_id = {i.id: i for i in current}
        queue = [by_id[i] for i in order]
        self.blocks = [queue.pop(0) if isinstance(b, BacklogItem) else b for b in self.blocks]

    def render(self) -> str:
        lines: list[str] = []
        for b in self.blocks:
            lines.extend(b.render() if isinstance(b, BacklogItem) else [b])
        text = "\n".join(lines)
        return text + "\n" if self.final_newline else text


def same_work(a: str, b: str) -> bool:
    """Whether two titles name the same task in nearly the same words. "Part 1" and "Part 2" never do."""
    one, two = (set(re.findall(r"[a-z0-9]+", t.lower())) for t in (a, b))
    numbers = [{w for w in words if any(c.isdigit() for c in w)} for words in (one, two)]
    if all(numbers) and numbers[0] != numbers[1]:
        return False
    return len(one & two) >= 0.75 * len(one | two) if one | two else a == b


def resolve_ref(ref: str, new_ids: list[str]) -> str:
    """The id behind what a new task says it waits for: "#2" is the second task of the same list."""
    if not ref.startswith("#"):
        return ref
    n = int(ref[1:]) if ref[1:].isdecimal() else 0
    if not 1 <= n <= len(new_ids):
        raise ValueError(f"there is no task {ref} in this list")
    return new_ids[n - 1]


def parse(text: str) -> Backlog:
    if "\r" in text:
        raise BacklogError(1, "Windows line endings are not supported; save the file with LF line endings")
    final_newline = text.endswith("\n")
    raw_lines = text.split("\n")
    if final_newline:
        raw_lines.pop()
    blocks: list[str | BacklogItem] = []
    lines: dict[str, int] = {}
    current: BacklogItem | None = None
    for lineno, raw in enumerate(raw_lines, start=1):
        if current is not None and raw.startswith("  ") and raw.strip():
            current.notes.append(raw)
            continue
        current = None
        if not raw.startswith("- ["):
            blocks.append(raw)
            continue
        if raw != raw.rstrip():
            raise BacklogError(lineno, "trailing whitespace on a task line")
        m = _ITEM_RE.match(raw)
        if (not m and _AFTER_RE.match(raw)) or (m and "after" in m.group("flags").split(", ")):
            raise BacklogError(
                lineno, "what a task waits for comes last between the brackets: '(P2, after T-001, T-002)'"
            )
        if not m:
            raise BacklogError(
                lineno, "task line does not match '- [ ] T-001 (P1, ~S) Title — acceptance: …'"
            )
        flags = [f for f in m.group("flags").split(", ") if f]
        unknown = set(flags) - FLAGS
        if unknown:
            raise BacklogError(lineno, f"unknown flag(s) {', '.join(sorted(unknown))}")
        rest = m.group("rest")
        title, sep, acceptance = rest.partition(ACCEPT_SEP)
        if not sep:
            if ACCEPT_SEP.strip() in title:
                raise BacklogError(lineno, "malformed acceptance text (nothing after 'acceptance:')")
            acceptance_value: str | None = None
        elif not acceptance or acceptance != acceptance.strip() or ACCEPT_SEP in acceptance:
            raise BacklogError(lineno, "malformed acceptance text")
        else:
            acceptance_value = acceptance
        if title != title.strip():
            raise BacklogError(lineno, "title has extra spaces")
        item_id = m.group("id")
        if item_id in lines:
            raise BacklogError(lineno, f"duplicate task id {item_id}")
        lines[item_id] = lineno
        size = m.group("size")
        current = BacklogItem(
            id=item_id,
            title=title,
            priority=int(m.group("prio")[1]),
            size=Size(size) if size else None,
            done=m.group("done") == "x",
            acceptance=acceptance_value,
            flags=flags,
            after=m.group("after").split(", ") if m.group("after") else [],
        )
        try:
            current.validate_after()
        except ValueError as exc:
            raise BacklogError(lineno, str(exc)) from exc
        blocks.append(current)
    doc = Backlog(blocks, final_newline)
    try:
        doc.check_dependencies()
    except DependencyError as exc:
        raise BacklogError(lines[exc.item_id], str(exc)) from exc
    return doc


NEW_BACKLOG = (
    "# Backlog\n\n<!-- Task syntax: - [ ] T-001 (P1, ~S) Title — acceptance: how we know it is done · "
    "(P1, ~S, after T-001) waits until T-001 is done and merged -->\n"
)
