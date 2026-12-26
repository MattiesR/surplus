"""Task selection (plan §7.4) — pure. Which task an automatic run works on (ADR 0016).

1. **Eligible:** the project is active and not over its fair share (below), the task is open, not proposed,
   not blocked, has no question waiting for the user, and no run of it is waiting for review (no second run
   while the user has not looked at the first). Every task it depends on is finished and merged (ADR 0060).
   The project has fewer than `MAX_TO_MERGE` tasks whose work waits to be merged (ADR 0066).
2. **Order:** tasks with a freshly answered question first (they were waiting for the user), then project
   priority (1 = most important), then task priority (P0 first), then backlog order (the user's ordering,
   which stands in for goal order: tasks do not reference goals).
3. **Size fit:** a task needs room: S 5, M 15, L 30 pp of the 5-hour window (unsized = M). A task that does
   not fit is skipped, except an L task in a slot that fits at least an S: it is chosen in *split* mode, and
   the agent proposes smaller tasks instead of starting it.
4. **Fair share** over a rolling 7 days: a project that already had more than `max_share` of all agent spend
   is skipped *while another project has eligible work* (work-conserving: a lone project may use everything).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum

SIZE_NEED: Mapping[str | None, float] = {"S": 5.0, "M": 15.0, "L": 30.0, None: 15.0}
SPLIT_MIN = SIZE_NEED["S"]
MAX_TO_MERGE = 3  # more unmerged work in one project mostly gives conflicts, and runs that only solve those


class Mode(StrEnum):
    WORK = "work"
    SPLIT = "split"  # propose smaller tasks instead of starting this one


@dataclass(frozen=True)
class Candidate:
    project_id: str
    project_priority: int  # 1..5, 1 first
    max_share: float  # 0..1, project.md max_share_of_surplus
    task_id: str
    task_priority: int  # 0..3, P0 first
    position: int  # index in backlog.md
    size: str | None  # "S" | "M" | "L" | None
    answered: bool = False  # a question about this task was answered since its last run
    question_pending: bool = False  # a question about this task waits for the user
    awaiting_review: bool = False  # a run of this task waits for merge/discard
    waits_for: tuple[str, ...] = ()  # tasks it depends on that are not done yet
    waits_for_review: tuple[str, ...] = ()  # and those that are done, but whose run waits for merge/discard
    to_merge: tuple[str, ...] = ()  # the project's tasks whose work waits for merge/discard
    active: bool = True  # project status active, task open, not proposed, not blocked

    @property
    def project_full(self) -> bool:
        return len(self.to_merge) >= MAX_TO_MERGE


@dataclass(frozen=True)
class Choice:
    project_id: str
    task_id: str
    mode: Mode
    reason: str


@dataclass(frozen=True)
class Selection:
    choice: Choice | None
    skipped: tuple[tuple[str, str], ...] = field(default=())  # (project/task, why), for the decision log


def project_shares(spend: Mapping[str, float]) -> dict[str, float]:
    """Share of the agents' 7-day spend per project (0..1)."""
    total = sum(max(0.0, v) for v in spend.values())
    return {p: (max(0.0, v) / total if total > 0 else 0.0) for p, v in spend.items()}


def _fits(c: Candidate, room: float) -> Mode | None:
    need = SIZE_NEED.get(c.size, SIZE_NEED[None])
    if room >= need:
        return Mode.WORK
    if c.size == "L" and room >= SPLIT_MIN:
        return Mode.SPLIT
    return None


def select_task(candidates: Sequence[Candidate], room: float, spend_7d: Mapping[str, float]) -> Selection:
    """`room` = pp of the 5-hour window the run may use (the planner's allowed_now)."""
    skipped: list[tuple[str, str]] = []
    usable: list[tuple[Candidate, Mode]] = []
    for c in candidates:
        name = f"{c.project_id}/{c.task_id}"
        if not c.active:
            continue  # not a candidate at all: done, proposed, blocked or a paused project
        if c.waits_for:  # first: an answer or a review would not let it start either
            skipped.append((name, f"{AFTER_WHY}{', '.join(c.waits_for)}"))
        elif c.question_pending:
            skipped.append((name, ANSWER_WHY))
        elif c.awaiting_review:
            skipped.append((name, REVIEW_WHY))
        elif c.waits_for_review:
            skipped.append((name, f"{AFTER_REVIEW_WHY}{', '.join(c.waits_for_review)}"))
        elif c.project_full:
            skipped.append((name, f"{FULL_WHY}{', '.join(c.to_merge)}"))
        elif (mode := _fits(c, room)) is None:
            skipped.append((name, f"needs {SIZE_NEED.get(c.size, 15.0):.0f} pp, {room:.1f} available"))
        else:
            usable.append((c, mode))

    shares = project_shares(spend_7d)
    projects = {c.project_id for c, _ in usable}
    over = {
        p
        for p in projects
        if len(projects) > 1
        and shares.get(p, 0.0) > next(c.max_share for c, _ in usable if c.project_id == p)
    }
    if over and over != projects:
        for c, _ in usable:
            if c.project_id in over:
                skipped.append(
                    (
                        f"{c.project_id}/{c.task_id}",
                        f"over its fair share ({shares[c.project_id]:.0%} in 7 days)",
                    )
                )
        usable = [(c, m) for c, m in usable if c.project_id not in over]

    if not usable:
        return Selection(None, tuple(skipped))
    c, mode = min(
        usable,
        key=lambda cm: (
            not cm[0].answered,
            cm[0].project_priority,
            cm[0].task_priority,
            cm[0].position,
            cm[1] is Mode.SPLIT,  # with everything else equal, real work before splitting
        ),
    )
    why = [
        "your answer unblocked it" if c.answered else f"project priority {c.project_priority}",
        f"P{c.task_priority}",
        f"#{c.position + 1} in the backlog",
    ]
    if mode is Mode.SPLIT:
        why.append(f"too large for {room:.1f} pp: the agent proposes smaller tasks")
    return Selection(Choice(c.project_id, c.task_id, mode, ", ".join(why)), tuple(skipped))


REVIEW_WHY = "a run of it waits for your review"
ANSWER_WHY = "waits for your answer to a question"
AFTER_WHY = "waits until these tasks are done: "
AFTER_REVIEW_WHY = "waits for your review of the runs on: "
FULL_WHY = "this project has enough work waiting for your review: "


@dataclass(frozen=True)
class Idle:
    """Why nothing could start, counted: what the user can do to give the agents work."""

    review: int  # open tasks held back by a run that waits for review: theirs, one they need, or too many
    answer: int  # open tasks held back by a question
    too_large: int
    fair_share: int
    proposed: int  # tasks an agent proposed that the user has not accepted yet
    after: int = 0  # open tasks that depend on a task that is not done

    @property
    def user_can_unblock(self) -> bool:
        return self.review + self.answer + self.proposed > 0

    def describe(self) -> str:
        parts = [
            f"{self.review} {_tasks(self.review)} {_wait(self.review)} for your review of a run"
            if self.review
            else "",
            f"{self.answer} {_tasks(self.answer)} {_wait(self.answer)} for an answer" if self.answer else "",
            f"{self.proposed} proposed {_tasks(self.proposed)} {_wait(self.proposed)} for you to accept them"
            if self.proposed
            else "",
            f"{self.after} {_tasks(self.after)} {_wait(self.after)} for other tasks to be done"
            if self.after
            else "",
            f"{self.too_large} {_tasks(self.too_large)} too large for the room" if self.too_large else "",
            f"{self.fair_share} over the fair share" if self.fair_share else "",
        ]
        said = [p for p in parts if p]
        return "nothing to run: " + ("; ".join(said) if said else "no open tasks")


def _tasks(n: int) -> str:
    return "task" if n == 1 else "tasks"


def _wait(n: int) -> str:
    return "waits" if n == 1 else "wait"


def idle(skipped: Sequence[tuple[str, str]], proposed: int) -> Idle:
    whys = [why for _, why in skipped]
    return Idle(
        review=sum(w == REVIEW_WHY or w.startswith((AFTER_REVIEW_WHY, FULL_WHY)) for w in whys),
        answer=sum(w == ANSWER_WHY for w in whys),
        too_large=sum(w.startswith("needs ") for w in whys),
        fair_share=sum(w.startswith("over its fair share") for w in whys),
        proposed=proposed,
        after=sum(w.startswith(AFTER_WHY) for w in whys),
    )
