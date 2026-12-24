"""Read `~/.config/surplus/secrets.env` (plan §9.3). Values are never logged, printed or returned by the API.

Only `CLAUDE_CODE_OAUTH_TOKEN` is ever handed to anything outside Surplus, and only to the official Claude
CLI inside a run container (plan §9.4). `TELEGRAM_BOT_TOKEN`, `NTFY_URL`, `VAPID_PRIVATE_KEY`, `SMTP_*` and
`CALENDAR_ICS_URL` and `ICS_URL` are used by Surplus itself, to talk to its own bot, to push to the phone, to
send the digest by e-mail and to read when the user's calendar is busy (every hour, or only on demand).
"""

from __future__ import annotations

import os
import stat
from collections.abc import Collection, Mapping
from pathlib import Path

import structlog

log = structlog.get_logger(__name__)

CLAUDE_TOKEN = "CLAUDE_CODE_OAUTH_TOKEN"  # noqa: S105 - a variable name, not a secret
TELEGRAM_TOKEN = "TELEGRAM_BOT_TOKEN"  # noqa: S105 - the Phase 6 bot (ADR 0026); Surplus itself uses it
VAPID_KEY = "VAPID_PRIVATE_KEY"  # signs the installed app's notifications (ADR 0035); made on first use
NTFY_URL = "NTFY_URL"  # ntfy pushes (ADR 0032): the topic URL is a secret, anyone who knows it reads along
CALENDAR_URL = "CALENDAR_ICS_URL"  # busy times for v2 (ADR 0048): whoever has the link can read the calendar
ICS_URL = "ICS_URL"  # the same kind of link, but fetched only when the user asks (ADR 0049)
# The e-mail digest (ADR 0044): only the password is secret, the rest lives next to it.
SMTP_KEYS = ("SMTP_HOST", "SMTP_PORT", "SMTP_SECURITY", "SMTP_USER", "SMTP_PASSWORD", "SMTP_FROM", "SMTP_TO")


def parse_env(text: str) -> dict[str, str]:
    """KEY=VALUE lines; `#` comments, blank lines, `export ` prefixes and matching quotes are handled."""
    out: dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        line = line.removeprefix("export ").strip()
        key, sep, value = line.partition("=")
        key = key.strip()
        if not sep or not key.isidentifier():
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        out[key] = value
    return out


def read_secrets(path: Path, names: Collection[str]) -> dict[str, str]:
    """The non-empty ones of `names`, from one read. Refuses a file that other users can read."""
    try:
        st = path.stat()
    except FileNotFoundError:
        return {}
    if st.st_mode & (stat.S_IRWXG | stat.S_IRWXO):
        log.warning("secrets.insecure_permissions", path=str(path), mode=oct(st.st_mode & 0o777))
        return {}
    values = parse_env(path.read_text(encoding="utf-8"))
    return {n: values[n] for n in names if values.get(n)}


def read_secret(path: Path, name: str) -> str | None:
    """One secret, or None."""
    return read_secrets(path, (name,)).get(name)


def has_secret(path: Path, name: str) -> bool:
    return read_secret(path, name) is not None


def _other_lines(path: Path, names: Collection[str]) -> list[str]:
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    return [ln for ln in lines if ln.strip().removeprefix("export ").partition("=")[0].strip() not in names]


def _line(name: str, value: str) -> str:
    if not name.isidentifier() or value.splitlines() not in ([], [value]):
        raise ValueError("a secret is one line, under a plain variable name")
    line = f"{name}={value}"
    # A value with its own outer quotes or spaces would lose them when read back: quote it once more.
    return line if parse_env(line).get(name) == value else f'{name}="{value}"'


def write_secret(path: Path, name: str, value: str) -> None:
    """Set one KEY=value line in the secrets file (0600), keeping every other line. Never logs the value."""
    replace_secrets(path, (name,), {name: value})


def replace_secrets(path: Path, names: Collection[str], values: Mapping[str, str]) -> None:
    """Drop every line of `names` and write `values`, in one step: a reader never sees half of a new setup."""
    new = [_line(name, value) for name, value in values.items()]
    _write(path, _other_lines(path, {*names, *values}) + new)


def remove_secret(path: Path, name: str) -> bool:
    """Drop every line of one secret, keeping the rest; False when it was not there."""
    return remove_secrets(path, (name,))


def remove_secrets(path: Path, names: Collection[str]) -> bool:
    """Drop every line of `names`, keeping the rest; False when none was there."""
    if not path.exists():
        return False
    kept = _other_lines(path, names)
    if len(kept) == len(path.read_text(encoding="utf-8").splitlines()):
        return False
    _write(path, kept)
    return True


def _write(path: Path, kept: list[str]) -> None:
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write("".join(f"{ln}\n" for ln in kept))
    tmp.chmod(0o600)
    tmp.replace(path)
