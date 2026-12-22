"""What the user asks for while reviewing, as backlog tasks (Telegram, ADR 0026; Review page, ADR 0036)."""

from __future__ import annotations

from surplus.db.models import RunRow
from surplus.projects import backlog as bl

REQUEST_PRIORITY = 1  # the user asked for it in so many words: before agents' own suggestions (P2)
MAX_TITLE = 160
MAX_ACCEPTANCE = 1000


def _clip(text: str, limit: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def add_request(doc: bl.Backlog, wanted: str, run: RunRow | None = None) -> bl.BacklogItem:
    """Add the user's words as an open task; with `run`, as a change to that run's work."""
    wanted = wanted.replace(bl.ACCEPT_SEP.strip(), "- acceptance:")  # backlog.md's own separator
    head = tail = ""
    if run is not None:
        about = " ".join(x for x in (run.task_id, run.task_title) if x) or "its work"
        head = f"Revise r{run.id}" + (f" ({run.task_id})" if run.task_id else "") + ": "
        tail = _clip(f" (asked from the phone after r{run.id}: {about})", 300)
    title = head + _clip(wanted, MAX_TITLE)
    acceptance = _clip(wanted, MAX_ACCEPTANCE - len(tail)) + (f" {tail.strip()}" if tail else "")
    item = bl.BacklogItem(
        id=doc.next_id(), title=title, priority=REQUEST_PRIORITY, acceptance=acceptance.strip()
    )
    item.validate()
    doc.add(item)
    return item


def accept(doc: bl.Backlog, task_id: str) -> bool:
    """Let agents work on a proposed task; False when it was accepted or finished meanwhile."""
    item = doc.get(task_id)
    if not item.proposed:
        return False
    item.flags = [f for f in item.flags if f != "proposed"]
    return True
