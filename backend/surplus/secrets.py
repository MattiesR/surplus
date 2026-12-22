"""Read `~/.config/surplus/secrets.env` (plan §9.3). Values are never logged, printed or returned by the API.

Only `CLAUDE_CODE_OAUTH_TOKEN` is ever handed to anything outside Surplus, and only to the official Claude
CLI inside a run container (plan §9.4). `TELEGRAM_BOT_TOKEN`, `NTFY_URL` and `VAPID_PRIVATE_KEY` are used by
Surplus itself, to talk to its own bot and to push to the phone.
"""

from __future__ import annotations

import os
import stat
from pathlib import Path

import structlog

log = structlog.get_logger(__name__)

CLAUDE_TOKEN = "CLAUDE_CODE_OAUTH_TOKEN"  # noqa: S105 - a variable name, not a secret
TELEGRAM_TOKEN = "TELEGRAM_BOT_TOKEN"  # noqa: S105 - the Phase 6 bot (ADR 0026); Surplus itself uses it
VAPID_KEY = "VAPID_PRIVATE_KEY"  # signs the installed app's notifications (ADR 0035); made on first use
NTFY_URL = "NTFY_URL"  # ntfy pushes (ADR 0032): the topic URL is a secret, anyone who knows it reads along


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


def read_secret(path: Path, name: str) -> str | None:
    """One secret, or None. Refuses a file that other users can read."""
    try:
        st = path.stat()
    except FileNotFoundError:
        return None
    if st.st_mode & (stat.S_IRWXG | stat.S_IRWXO):
        log.warning("secrets.insecure_permissions", path=str(path), mode=oct(st.st_mode & 0o777))
        return None
    value = parse_env(path.read_text(encoding="utf-8")).get(name)
    return value or None


def has_secret(path: Path, name: str) -> bool:
    return read_secret(path, name) is not None


def _other_lines(path: Path, name: str) -> list[str]:
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    return [ln for ln in lines if ln.strip().removeprefix("export ").partition("=")[0].strip() != name]


def write_secret(path: Path, name: str, value: str) -> None:
    """Set one KEY=value line in the secrets file (0600), keeping every other line. Never logs the value."""
    if not name.isidentifier() or "\n" in value or "\r" in value:
        raise ValueError("a secret is one line, under a plain variable name")
    kept = _other_lines(path, name)
    kept.append(f"{name}={value}")
    _write(path, kept)


def remove_secret(path: Path, name: str) -> bool:
    """Drop every line of one secret, keeping the rest; False when it was not there."""
    if not path.exists():
        return False
    kept = _other_lines(path, name)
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
