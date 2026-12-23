"""One tiny Claude message that opens the usage windows, so that Claude reports their reset times (ADR 0040).

The zero-quota probe stays the primary source. After a reset no window is open until somebody sends a
message, and until then there may be no reset time to read. This sends that message with the official CLI:
Haiku, one turn, no tools, no settings, hooks or MCP servers, a one-line system prompt, from an empty folder.

- It runs on the user's own CLI login: keys and tokens in Surplus's environment never reach it (as in the
  help chat), so it cannot be billed to an API key.
- The session is not saved. A saved one would look like the user working, and hold back the automatic runs
  this message is for. Its usage is returned instead, tagged as Surplus's own.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from surplus.chat.service import chat_env
from surplus.clock import Clock
from surplus.collector.jsonl import parse_record
from surplus.collector.limits import LimitFormatError, parse_rate_limit_event
from surplus.domain.models import LimitReading, ResetMessage, UsageEvent, UsageSourceKind

MESSAGE = "Reply with: ok"
MESSAGE_ARGS = (
    "-p",
    "--output-format",
    "stream-json",
    "--verbose",
    "--model",
    "haiku",
    "--max-turns",
    "1",
    "--restricted",
    "--tools",
    "",
    "--permission-prompts",
    "none",
    "--strict-mcp-config",
    "--disable-slash-commands",
    "--no-session-persistence",
    "--system-prompt",
    "Reply with one word.",
)


class MessageError(RuntimeError):
    """The message failed or was refused."""


def parse_stream(out: bytes, clock: Clock) -> ResetMessage:
    """The reset times and usage in the CLI's stream. Raises MessageError unless Claude answered."""
    now = clock.now()
    readings: dict[str, LimitReading] = {}
    usage: dict[str, UsageEvent] = {}
    answered = False
    for line in out.splitlines():
        try:
            msg = json.loads(line)
        except (json.JSONDecodeError, UnicodeDecodeError):
            continue
        if not isinstance(msg, dict):
            continue
        kind = msg.get("type")
        if kind == "rate_limit_event":
            try:
                readings.update({r.bucket: r for r in parse_rate_limit_event(msg, now)})
            except LimitFormatError:
                continue  # the probe that follows is the better source anyway
        elif kind == "assistant":
            event = parse_record(
                {**msg, "timestamp": now.isoformat()}, source=UsageSourceKind.AGENT, is_agent=True
            )
            if event is not None:
                usage[event.message_id] = event
        elif kind == "result":
            if msg.get("is_error"):
                raise MessageError(str(msg.get("result") or "Claude returned an error")[:300])
            answered = True
    if not answered:
        raise MessageError("the CLI ended without an answer")
    return ResetMessage(readings=list(readings.values()), usage=list(usage.values()))


async def send_message(claude_bin: str, workdir: Path, clock: Clock, timeout: float = 45.0) -> ResetMessage:
    workdir.mkdir(parents=True, exist_ok=True)
    proc = await asyncio.create_subprocess_exec(
        claude_bin,
        *MESSAGE_ARGS,
        cwd=workdir,
        env=chat_env(),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        out, err = await asyncio.wait_for(proc.communicate(MESSAGE.encode()), timeout)
    except TimeoutError as exc:
        raise MessageError(f"no answer within {timeout:.0f}s") from exc
    finally:
        if proc.returncode is None:  # timed out, or Surplus is stopping: never leave the CLI behind
            proc.kill()
            await proc.wait()
    try:
        return parse_stream(out, clock)
    except MessageError as exc:
        detail = err.decode(errors="replace").strip()[-300:]
        raise MessageError(f"{exc}: {detail}" if detail else str(exc)) from exc
