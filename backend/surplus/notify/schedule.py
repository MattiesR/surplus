"""When the bot speaks up on its own (plan §10.2): the daily digest, question reminders, stale readings. Pure.

- **Digest:** opt-in at a local time ("08:00"). It is sent once per day, within 2 hours after that time, so a
  restart a little later still sends it but a server started in the evening does not send the morning one.
- **Question reminders:** at most one per project per day, only for questions older than a day (the first
  message about a question went out with its run report).
- **Stale readings:** no percent reading for more than 24 hours means the plan is guessing; say so once,
  until readings come back.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

DIGEST_WINDOW = timedelta(hours=2)
REMIND_EVERY = timedelta(days=1)
REMIND_AFTER = timedelta(days=1)
STALE_AFTER = timedelta(hours=24)
_TIME = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")


def parse_time(text: str) -> time:
    m = _TIME.match(text.strip())
    if not m:
        raise ValueError("use a 24-hour time such as 08:00")
    return time(int(m[1]), int(m[2]))


def digest_due(now_local: datetime, at: time | None, last_sent: date | None) -> bool:
    if at is None or last_sent == now_local.date():
        return False
    start = datetime.combine(now_local.date(), at, now_local.tzinfo)
    return start <= now_local < start + DIGEST_WINDOW


@dataclass(frozen=True)
class Reminder:
    project_id: str
    count: int
    oldest: datetime


def reminders_due(
    pending: Iterable[tuple[str, datetime]], reminded: Mapping[str, datetime], now: datetime
) -> list[Reminder]:
    """`pending` = (project, asked_at) per open question; `reminded` = last reminder per project."""
    old: dict[str, list[datetime]] = {}
    for project, asked in pending:
        if now - asked >= REMIND_AFTER:
            old.setdefault(project, []).append(asked)
    return [
        Reminder(p, len(times), min(times))
        for p, times in sorted(old.items())
        if p not in reminded or now - reminded[p] >= REMIND_EVERY
    ]


def readings_stale(newest: datetime | None, now: datetime) -> bool:
    return newest is None or now - newest > STALE_AFTER
