"""What the bot says and what its buttons mean (plan §10.2-10.3). Pure: no I/O, no clock.

Callback data (at most 64 bytes, Telegram's limit):
- `m:<run>` / `d:<run>`: ask to merge / discard a run. Both change code or delete work, so they only ask.
- `mc:<run>:<expires>` / `dc:<run>:<expires>`: the confirmation, valid until `expires` (unix seconds, 5 min).
- `r:<run>:g` / `r:<run>:b`: rate a run 👍 / 👎. It changes no code, so it works at once and can be changed.
- `q:<run>:<Qn>:<i>`: answer question Qn of a run with option i; `q:<run>:<Qn>:s` skips it.
- `pa:<project>:<task>`: accept a proposed task (rejecting it stays in the dashboard: it deletes the task).
- `c:<command>`: the same as typing /<command>.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from datetime import datetime, timedelta

from surplus.notify.telegram_api import Button
from surplus.runner.state import Rating

CONFIRM_TTL = timedelta(minutes=5)
MAX_DATA = 64
COMMANDS = ("status", "review", "proposals", "inbox", "pause", "resume", "help", "unpair", "digest")

HELP = (
    "Surplus commands:\n"
    "/status: limits, the plan and what the agents do\n"
    "/review: runs that wait for you (merge or discard)\n"
    "/proposals: tasks agents proposed (accept them to give the agents work)\n"
    "/inbox: questions from agents\n"
    "/pause 3h: pause agent runs (30m, 4h, 2d or until-resume)\n"
    "/digest 08:00: a daily digest at that time (/digest off; /digest alone sends one now)\n"
    "/resume: end a pause\n"
    "/unpair: stop this chat from controlling Surplus\n"
    "Reply to a question with text to answer it in your own words.\n"
    'Reply to a run report with "revise: …" to add a task for the changes you want.'
)


@dataclass(frozen=True)
class Callback:
    kind: str  # merge_ask | merge | discard_ask | discard | rate | answer | accept | command
    run_id: int | None = None
    expires: int | None = None
    question: str | None = None
    option: int | None = None  # None with kind answer = skip
    project: str | None = None
    task: str | None = None
    command: str | None = None
    rating: Rating | None = None


_RUN = re.compile(r"^(m|d):(\d{1,9})$")
_CONFIRM = re.compile(r"^(mc|dc):(\d{1,9}):(\d{1,12})$")
_RATE = re.compile(r"^r:(\d{1,9}):(g|b)$")
_ANSWER = re.compile(r"^q:(\d{1,9}):(Q\d{1,3}):(\d|s)$")
_ACCEPT = re.compile(r"^pa:([A-Za-z0-9_.\-]{1,40}):(T-\d{1,5})$")
_COMMAND = re.compile(r"^c:([a-z]{1,20})$")


def parse_callback(data: str) -> Callback | None:
    """None for anything this bot did not make (or an older version made)."""
    if m := _RUN.match(data):
        return Callback("merge_ask" if m[1] == "m" else "discard_ask", run_id=int(m[2]))
    if m := _CONFIRM.match(data):
        return Callback("merge" if m[1] == "mc" else "discard", run_id=int(m[2]), expires=int(m[3]))
    if m := _RATE.match(data):
        return Callback("rate", run_id=int(m[1]), rating="good" if m[2] == "g" else "bad")
    if m := _ANSWER.match(data):
        return Callback("answer", run_id=int(m[1]), question=m[2], option=None if m[3] == "s" else int(m[3]))
    if m := _ACCEPT.match(data):
        return Callback("accept", project=m[1], task=m[2])
    if (m := _COMMAND.match(data)) and m[1] in COMMANDS:
        return Callback("command", command=m[1])
    return None


def parse_command(text: str) -> tuple[str, str] | None:
    """`/pause@SurplusBot 3h` → ("pause", "3h"); None for text that is not a command."""
    text = text.strip()
    if not text.startswith("/"):
        return None
    head, _, rest = text.partition(" ")
    name = head[1:].split("@", 1)[0].lower()
    return (name, rest.strip()) if name else None


def _fits(data: str) -> bool:
    return len(data.encode()) <= MAX_DATA


RATINGS: dict[Rating, str] = {"good": "👍 Good", "bad": "👎 Bad"}


def run_buttons(run_id: int, can_merge: bool, rating: Rating | None, waiting: bool) -> list[list[Button]]:
    """Rating a run stays possible after it was merged or discarded; the chosen rating has a check mark."""
    rows = [
        [Button(f"{text} ✓" if r == rating else text, f"r:{run_id}:{r[0]}") for r, text in RATINGS.items()]
    ]
    if waiting:
        merge = [Button("Merge", f"m:{run_id}")] if can_merge else []
        rows.append([*merge, Button("Discard", f"d:{run_id}")])
    return rows


def confirm_buttons(kind: str, run_id: int, now: datetime) -> list[list[Button]]:
    expires = int((now + CONFIRM_TTL).timestamp())
    label = "Yes, merge" if kind == "merge" else "Yes, discard"
    return [[Button(f"{label} (5 min)", f"{'mc' if kind == 'merge' else 'dc'}:{run_id}:{expires}")]]


def confirm_valid(cb: Callback, now: datetime) -> bool:
    return cb.expires is not None and now.timestamp() < cb.expires


def question_buttons(run_id: int, question_id: str, options: tuple[str, ...]) -> list[list[Button]]:
    rows = [[Button(_label(o), f"q:{run_id}:{question_id}:{i}")] for i, o in enumerate(options[:6])]
    rows.append([Button("Skip: the agent decides", f"q:{run_id}:{question_id}:s")])
    return rows


def accept_buttons(project_id: str, task_id: str) -> list[list[Button]] | None:
    data = f"pa:{project_id}:{task_id}"
    return [[Button("Accept", data)]] if _fits(data) and _ACCEPT.match(data) else None


def idle_buttons(review: int, proposed: int, answer: int) -> list[list[Button]]:
    row = []
    if review:
        row.append(Button(f"Review {review}", "c:review"))
    if proposed:
        row.append(Button(f"Proposals {proposed}", "c:proposals"))
    if answer:
        row.append(Button(f"Questions {answer}", "c:inbox"))
    return [row] if row else []


def _label(text: str, limit: int = 60) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _bullets(items: list[str], limit: int = 8) -> str:
    shown = [f"• {_label(i, 200)}" for i in items[:limit]]
    if len(items) > limit:
        shown.append(f"… and {len(items) - limit} more")
    return "\n".join(shown)


@dataclass(frozen=True)
class RunView:
    run_id: int
    project_name: str
    task_id: str | None
    task_title: str | None
    state: str
    exit_reason: str | None
    tests: str | None
    spent_pct: float | None
    commits: int
    trigger: str
    summary: str | None = None
    done: tuple[str, ...] = ()
    not_done: tuple[str, ...] = ()
    questions: int = 0
    rating: Rating | None = None
    auto_merged: bool = False


def run_text(v: RunView) -> str:
    title = " ".join(x for x in (v.task_id, v.task_title) if x) or "no task"
    facts = [
        v.state.replace("_", " ") + (f" ({v.exit_reason.replace('_', ' ')})" if v.exit_reason else ""),
        f"tests {v.tests}" if v.tests else "",
        f"{v.commits} commit{'s' if v.commits != 1 else ''}",
        f"~{v.spent_pct:.1f} pp of the 5-hour window" if v.spent_pct is not None else "",
        "started automatically" if v.trigger == "auto" else "",
        "merged by Surplus itself; Review has an Undo button" if v.auto_merged else "",
        f"rated {RATINGS[v.rating]}" if v.rating else "",
    ]
    parts = [f"r{v.run_id} · {v.project_name} · {title}", ", ".join(f for f in facts if f)]
    if v.summary:
        parts.append(v.summary.strip())
    if v.done:
        parts.append("Done:\n" + _bullets(list(v.done)))
    if v.not_done:
        parts.append("Not done:\n" + _bullets(list(v.not_done)))
    if v.questions:
        parts.append(f"{v.questions} question{'s' if v.questions != 1 else ''} below.")
    return "\n\n".join(parts)


def question_text(
    project_name: str, run_id: int, question_id: str, text: str, recommended: str | None
) -> str:
    rec = f"\n\nRecommended: {recommended}" if recommended else ""
    head = f"❓ {project_name} · r{run_id} {question_id}"
    return f"{head}\n\n{text}{rec}\n\nTap an option or reply with your own answer."


def idle_text(allowed_now: float, review: int, proposed: int, answer: int) -> str:
    lines = [
        f"Agents are idle: the plan allows {allowed_now:.1f} pp of the 5-hour window, but nothing can run."
    ]
    if review:
        lines.append(
            f"• {review} task{'s' if review != 1 else ''} wait{'s' if review == 1 else ''} for your review"
        )
    if proposed:
        lines.append(f"• {proposed} proposed task{'s' if proposed != 1 else ''} to accept")
    if answer:
        lines.append(
            f"• {answer} task{'s' if answer != 1 else ''} wait{'s' if answer == 1 else ''} for an answer"
        )
    return "\n".join(lines)


@dataclass(frozen=True)
class StatusView:
    buckets: tuple[tuple[str, float, datetime | None], ...]  # (bucket, used %, next reset)
    decision: str | None
    paused: str | None
    auto: bool
    active_runs: tuple[str, ...]
    review: int
    questions: int
    proposed: int


_BUCKET_NAMES = {"five_hour": "5-hour window", "seven_day": "week"}


def status_text(s: StatusView, now: datetime) -> str:
    lines = []
    for bucket, used, reset in s.buckets:
        name = _BUCKET_NAMES.get(bucket, bucket.replace("_", " "))
        when = f", resets in {_span(reset - now)}" if reset and reset > now else ""
        lines.append(f"{name}: {used:.0f}% used{when}")
    lines.append("")
    lines.append(f"Paused: {s.paused}" if s.paused else f"Automatic runs: {'on' if s.auto else 'off'}")
    if s.decision:
        lines.append(f"Dispatcher: {s.decision}")
    lines.append(f"Running: {', '.join(s.active_runs)}" if s.active_runs else "Running: nothing")
    waiting = [
        f"{s.review} to review" if s.review else "",
        f"{s.questions} questions" if s.questions else "",
        f"{s.proposed} proposals" if s.proposed else "",
    ]
    if any(waiting):
        lines.append("Waiting for you: " + ", ".join(w for w in waiting if w))
    return "\n".join(lines)


def _span(d: timedelta) -> str:
    minutes = max(0, int(d.total_seconds() // 60))
    days, rem = divmod(minutes, 24 * 60)
    hours, mins = divmod(rem, 60)
    if days:
        return f"{days}d {hours}h"
    return f"{hours}h {mins:02d}m" if hours else f"{mins}m"


@dataclass(frozen=True)
class DigestView:
    day: datetime  # local time the digest is for
    finished: int  # runs that ended in the last 24 h
    merged: int
    waiting: int  # of those, still waiting for review
    failed: int
    spent_pct: float  # their estimated spend, pp of 5-hour windows
    week_used: float | None
    week_reset: datetime | None
    agent_room: float | None  # pp of the week the plan still gives agents
    review: int
    questions: int
    proposed: int
    good: int = 0  # the user's ratings of those runs
    bad: int = 0


def digest_text(d: DigestView, now: datetime) -> str:
    lines = [f"☀️ Surplus digest · {d.day:%a %d %b}", ""]
    if d.finished:
        parts = [
            f"{n} {what}"
            for n, what in ((d.merged, "merged"), (d.waiting, "to review"), (d.failed, "failed"))
            if n
        ]
        lines.append(
            f"Last 24 h: {d.finished} run{'s' if d.finished != 1 else ''} finished"
            + (f" ({', '.join(parts)})" if parts else "")
            + f", ~{d.spent_pct:.0f} pp of 5-hour windows."
        )
    else:
        lines.append("Last 24 h: no agent runs finished.")
    if d.good or d.bad:
        unrated = d.finished - d.good - d.bad
        lines.append(
            f"Your ratings: 👍 {d.good} · 👎 {d.bad}" + (f" · {unrated} not rated." if unrated else ".")
        )
    if d.week_used is not None:
        reset = f", resets in {_span(d.week_reset - now)}" if d.week_reset and d.week_reset > now else ""
        lines.append(f"Week: {d.week_used:.0f}% used{reset}.")
    if d.agent_room is not None:
        lines.append(f"Plan: {d.agent_room:.0f} pp of the week left for agents.")
    waiting = [
        f"{d.review} to review" if d.review else "",
        f"{d.questions} questions" if d.questions else "",
        f"{d.proposed} proposals" if d.proposed else "",
    ]
    if any(waiting):
        lines.append("Waiting for you: " + ", ".join(w for w in waiting if w) + ".")
    return "\n".join(lines)


def reminder_text(project_name: str, count: int, oldest: datetime, now: datetime) -> str:
    q = "question waits" if count == 1 else "questions wait"
    age = _span(now - oldest)
    return f"⏳ {project_name}: {count} {q} for you (the oldest for {age}). Its tasks hold until then."


STALE_TEXT = (
    "⚠️ No limit reading for more than 24 hours: the plan is guessing and agents may hold back. "
    "Check `surplus doctor` on the computer."
)
FRESH_TEXT = "✅ Limit readings are back."
TEST_TEXT = "✅ Test message from Surplus. Run reports, questions and alerts arrive in this chat."


def failed_text(run_id: int, project_name: str, task: str, error: str | None) -> str:
    why = f": {_label(error, 300)}" if error else ""
    return f"❌ r{run_id} · {project_name} · {task or 'no task'} failed{why}"


REVISE = re.compile(r"^\s*revise\s*:\s*(.+)$", re.IGNORECASE | re.DOTALL)


def parse_revise(text: str) -> str | None:
    """`revise: also handle X` → "also handle X"; None for other text."""
    m = REVISE.match(text)
    return " ".join(m[1].split()) if m and m[1].strip() else None


def paused_text(project_name: str, reason: str) -> str:
    return (
        f"⚠️ {project_name} is paused: {reason}. Look at its runs, then set it active again in the dashboard."
    )


# ------------------------------------------------------------------ one-way pushes (ntfy, ADR 0032)


@dataclass(frozen=True)
class Push:
    """A one-way notification: no buttons, so every text says where to act instead."""

    title: str
    message: str
    priority: int = 3  # ntfy's scale: 1 min, 3 default, 5 max
    tags: tuple[str, ...] = ()  # ntfy turns known tags (emoji short codes) into icons
    url: str = "/"  # the page the installed app opens (ADR 0035); ntfy does not use it


def run_push(v: RunView) -> Push:
    waiting = v.state == "awaiting_feedback"
    body = run_text(replace(v, questions=0))
    if v.questions:
        body += f"\n\nQuestions for you: {v.questions}, each in its own push."
    if waiting:
        body += "\n\nMerge or discard it in the dashboard, in Telegram or with `surplus runs`."
    what = "waits for review" if waiting else v.state.replace("_", " ")
    return Push(
        title=f"Surplus · r{v.run_id} {what} · {v.project_name}",
        message=body,
        tags=("robot",),
        url=f"/review/{v.run_id}" if waiting else f"/runs/{v.run_id}",
    )


def question_push(
    project_name: str,
    run_id: int,
    question_id: str,
    text: str,
    options: tuple[str, ...],
    recommended: str | None,
) -> Push:
    lines = [text]
    if options:
        lines.append("\n".join(f"• {_label(o, 200)}" for o in options[:6]))
    if recommended:
        lines.append(f"Recommended: {recommended}")
    lines.append("Answer it in the dashboard's Inbox or in Telegram; until then its task waits.")
    return Push(
        title=f"Surplus · {project_name} · r{run_id} {question_id}",
        message="\n\n".join(lines),
        priority=4,
        tags=("question",),
        url="/inbox",
    )


def alert_push(text: str, *, priority: int = 4, tags: tuple[str, ...] = ("warning",), url: str = "/") -> Push:
    """An alert (paused project, failed run, stale readings, idle agents): its text says it all."""
    return Push(title="Surplus", message=text, priority=priority, tags=tags, url=url)
