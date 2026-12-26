"""Turn the CLI's `--output-format stream-json --include-partial-messages` lines into chat events — pure.

Events (one JSON object per line on the wire):
- `session`: the session started (`session_id`, `model`)
- `text`: a piece of the answer (`text`), in order
- `tool`: Claude used a tool (`text` = "Read: backend/…", `is_error` when the tool was refused or failed)
- `done`: the turn ended (`session_id`, `is_error`, `subtype`, `turns`)
- `error`: something went wrong outside the model (`message`)
- `notice`: something the user should know about this answer (`text`); written by the service
- `session_missing`: the CLI has no session with the id it had to resume (for the service only, never sent)

Text normally arrives as partial deltas. When a message had no deltas (an older CLI, or a recorded fixture),
its text is taken from the complete `assistant` record instead, so nothing is shown twice or lost.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

ChatEvent = dict[str, Any]
MAX_TOOL_TEXT = 300
STOPPED_EARLY = "Claude stopped with an error before this answer was complete. Ask again."
SESSION_MISSING = "No conversation found with session ID"  # what the CLI says, in the result or on stderr


@dataclass
class ChatStreamState:
    repo: str = ""  # absolute paths under it are shown relative
    session_id: str | None = None
    model: str | None = None
    has_text: bool = False
    streamed: set[str] = field(default_factory=set)  # message ids that had text deltas
    current_id: str | None = None
    finished: bool = False
    is_error: bool = False


def _rel(state: ChatStreamState, text: str) -> str:
    if state.repo and text.startswith(state.repo.rstrip("/") + "/"):
        return text[len(state.repo.rstrip("/")) + 1 :]
    return text


def tool_summary(state: ChatStreamState, name: str, inp: Any) -> str:
    if isinstance(inp, dict):
        parts = [
            _rel(state, str(inp[k]))
            for k in ("file_path", "pattern", "path", "glob")
            if isinstance(inp.get(k), str) and inp[k]
        ]
        if parts:
            text = f"{name}: {' · '.join(parts)}"
            return text if len(text) <= MAX_TOOL_TEXT else text[: MAX_TOOL_TEXT - 1] + "…"
    return name


def _separator(state: ChatStreamState) -> list[ChatEvent]:
    """A blank line between text blocks of different messages (text before and after a tool call)."""
    return [{"type": "text", "text": "\n\n"}] if state.has_text else []


def _session_missing(rec: dict[str, Any]) -> bool:
    """`--resume` failed before the model was asked anything (recorded with CLI 2.1.358)."""
    if rec.get("startup_failure_reason") == "resume_target_not_found":
        return True
    errors = rec.get("errors")
    return (
        not rec.get("num_turns")
        and isinstance(errors, list)
        and any(str(e).startswith(SESSION_MISSING) for e in errors)
    )


def handle_line(state: ChatStreamState, line: str | bytes) -> list[ChatEvent]:
    try:
        rec = json.loads(line)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return []
    if not isinstance(rec, dict):
        return []
    kind = rec.get("type")
    out: list[ChatEvent] = []

    if kind == "system" and rec.get("subtype") == "init":
        state.session_id = str(rec.get("session_id") or "") or state.session_id
        state.model = rec.get("model") if isinstance(rec.get("model"), str) else state.model
        out.append({"type": "session", "session_id": state.session_id, "model": state.model})

    elif kind == "stream_event":
        ev = rec.get("event") or {}
        etype = ev.get("type")
        if etype == "message_start":
            msg = ev.get("message") or {}
            state.current_id = str(msg.get("id") or "") or None
        elif etype == "content_block_start":
            block = ev.get("content_block") or {}
            if block.get("type") == "text":
                out.extend(_separator(state))
        elif etype == "content_block_delta":
            delta = ev.get("delta") or {}
            if delta.get("type") == "text_delta" and isinstance(delta.get("text"), str) and delta["text"]:
                if state.current_id:
                    state.streamed.add(state.current_id)
                state.has_text = True
                out.append({"type": "text", "text": delta["text"]})

    elif kind == "assistant":
        msg = rec.get("message") or {}
        mid = str(msg.get("id") or "")
        for block in msg.get("content") or []:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "text" and mid not in state.streamed:
                text = str(block.get("text") or "")
                if text.strip():
                    out.extend(_separator(state))
                    state.has_text = True
                    out.append({"type": "text", "text": text})
            elif block.get("type") == "tool_use":
                out.append(
                    {
                        "type": "tool",
                        "text": tool_summary(state, str(block.get("name")), block.get("input")),
                        "is_error": False,
                    }
                )

    elif kind == "user":
        content = (rec.get("message") or {}).get("content")
        for block in content if isinstance(content, list) else []:
            if isinstance(block, dict) and block.get("type") == "tool_result" and block.get("is_error"):
                raw = block.get("content")
                text = raw if isinstance(raw, str) else "tool call refused"
                out.append({"type": "tool", "text": _rel(state, text)[:MAX_TOOL_TEXT], "is_error": True})

    elif kind == "result":
        state.finished = True
        state.is_error = bool(rec.get("is_error"))
        if state.is_error and _session_missing(rec):
            return [{"type": "session_missing"}]
        state.session_id = str(rec.get("session_id") or "") or state.session_id
        # Running out of turns has its own text (`history.OUT_OF_TURNS`).
        if state.is_error and rec.get("subtype") != "error_max_turns":
            errors = rec.get("errors")
            why = rec.get("result") or "; ".join(map(str, errors if isinstance(errors, list) else []))
            out.append({"type": "error", "message": str(why or STOPPED_EARLY)[:1000]})
        out.append(
            {
                "type": "done",
                "session_id": state.session_id,
                "is_error": state.is_error,
                "subtype": str(rec.get("subtype") or "unknown"),
                "turns": int(rec.get("num_turns") or 0),
            }
        )
    return out
