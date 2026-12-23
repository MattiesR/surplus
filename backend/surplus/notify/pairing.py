"""Pairing the Telegram chat (plan §10.3): a one-time code from the dashboard or `surplus telegram pair`.

Only the paired chat is ever answered. The code is stored as a hash, expires after 10 minutes, is single use,
and burns after 5 wrong tries, so it cannot be guessed through the bot.

The bot's other settings (the digest time) and what it already sent live here too, in the `setting` table.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy.orm import Session

from surplus.db.models import SettingRow

CHAT_KEY = "telegram_chat"
CODE_KEY = "telegram_pairing"
CODE_TTL = timedelta(minutes=10)
MAX_ATTEMPTS = 5
CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no 0/O, 1/I: typed on a phone
CODE_LENGTH = 8


@dataclass(frozen=True)
class Paired:
    chat_id: int
    user_id: int
    name: str
    paired_at: datetime


@dataclass(frozen=True)
class Code:
    code: str
    expires_at: datetime


def _hash(code: str) -> str:
    return hashlib.sha256(code.strip().upper().encode()).hexdigest()


def get_setting(session: Session, key: str) -> dict[str, object] | None:
    row = session.get(SettingRow, key)
    if row is None:
        return None
    value = json.loads(row.value_json)
    return value if isinstance(value, dict) else None


def put_setting(session: Session, key: str, value: dict[str, object] | None) -> None:
    row = session.get(SettingRow, key)
    if value is None:
        if row is not None:
            session.delete(row)
            session.flush()
        return
    if row is None:
        session.add(SettingRow(key=key, value_json=json.dumps(value)))
    else:
        row.value_json = json.dumps(value)


def paired(session: Session) -> Paired | None:
    v = get_setting(session, CHAT_KEY)
    if v is None:
        return None
    try:
        return Paired(
            chat_id=int(str(v["chat_id"])),
            user_id=int(str(v["user_id"])),
            name=str(v.get("name", "")),
            paired_at=datetime.fromisoformat(str(v["paired_at"])),
        )
    except (KeyError, ValueError):
        return None


def issue_code(session: Session, now: datetime) -> Code:
    """A new code; any earlier one stops working."""
    code = "".join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LENGTH))
    expires = now + CODE_TTL
    put_setting(session, CODE_KEY, {"hash": _hash(code), "expires_at": expires.isoformat(), "attempts": 0})
    return Code(code, expires)


def redeem(session: Session, now: datetime, code: str, chat_id: int, user_id: int, name: str) -> bool:
    """Pair this chat if `code` is the current one. A wrong code counts as a try; the 5th burns the code."""
    v = get_setting(session, CODE_KEY)
    if v is None:
        return False
    try:
        expires = datetime.fromisoformat(str(v["expires_at"]))
        attempts = int(str(v.get("attempts", 0)))
        want = str(v["hash"])
    except (KeyError, ValueError):
        put_setting(session, CODE_KEY, None)
        return False
    if now >= expires:
        put_setting(session, CODE_KEY, None)
        return False
    if not hmac.compare_digest(_hash(code), want):
        if attempts + 1 >= MAX_ATTEMPTS:
            put_setting(session, CODE_KEY, None)
        else:
            put_setting(session, CODE_KEY, {**v, "attempts": attempts + 1})
        return False
    put_setting(session, CODE_KEY, None)
    put_setting(
        session,
        CHAT_KEY,
        {"chat_id": chat_id, "user_id": user_id, "name": name[:100], "paired_at": now.isoformat()},
    )
    return True


def unpair(session: Session) -> bool:
    had = paired(session) is not None
    put_setting(session, CHAT_KEY, None)
    put_setting(session, CODE_KEY, None)
    put_setting(session, STATE_KEY, None)
    return had


# ---------------------------------------------------------------------- the bot's other settings and memory

DIGEST_KEY = "telegram_digest"  # "HH:MM" local time, or absent (off)
STATE_KEY = "telegram_state"  # what was sent: {"digest_sent": "YYYY-MM-DD", "reminded": {project: iso}}


def digest_at(session: Session) -> str | None:
    v = get_setting(session, DIGEST_KEY)
    return str(v["at"]) if v and v.get("at") else None


def set_digest_at(session: Session, at: str | None) -> None:
    """`at` is validated by the caller (`schedule.parse_time`); None turns the digest off."""
    put_setting(session, DIGEST_KEY, {"at": at} if at else None)


def sent_state(session: Session) -> dict[str, object]:
    return get_setting(session, STATE_KEY) or {}


def save_sent_state(session: Session, state: dict[str, object]) -> None:
    put_setting(session, STATE_KEY, state)
