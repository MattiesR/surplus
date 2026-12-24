"""What a stored chat looks like, and how much of it is kept (ADR 0049) — pure.

An answer is stored as the page shows it: the events of its turn folded into one message. Until the turn has
ended the stored answer says "Interrupted.", so a crash of Surplus needs no repair afterwards.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Sequence
from typing import Annotated, Literal

from pydantic import BaseModel, Field

from surplus.chat.stream import MAX_TOOL_TEXT, ChatEvent

MAX_CHATS = 50
MAX_CHAT_CHARS = 400_000  # one chat; its oldest questions and answers go first
MAX_ANSWER_CHARS = 100_000
MAX_TOOLS = 200
MAX_TITLE = 80
INTERRUPTED = "Interrupted."
CUT_OFF = "This answer was too long to keep in full."
OUT_OF_TURNS = "Claude ran out of turns before finishing. Ask it to continue."


class ToolUse(BaseModel):
    text: str
    is_error: bool


class Question(BaseModel):
    role: Literal["user"]
    text: str


class Answer(BaseModel):
    role: Literal["assistant"]
    text: str
    tools: list[ToolUse]
    error: str | None
    done: bool = Field(description="False while Claude is still answering")
    model: str | None
    notice: str | None = Field(default=None, description="What the user should know about this answer")


ChatMessage = Annotated[Question | Answer, Field(discriminator="role")]


def clip_answer(answer: Answer) -> Answer:
    """Keep an answer within its size. A cut-off one has an error, so that a draft in it cannot be applied."""
    tools = [ToolUse(text=t.text[:MAX_TOOL_TEXT], is_error=t.is_error) for t in answer.tools[:MAX_TOOLS]]
    cut = len(answer.text) > MAX_ANSWER_CHARS
    return answer.model_copy(
        update={
            "tools": tools,
            "text": answer.text[:MAX_ANSWER_CHARS],
            "error": CUT_OFF if cut else answer.error,
        }
    )


def fold_answer(events: Iterable[ChatEvent]) -> Answer:
    """The answer so far; `applyEvent` in the page (`lib/chat.ts`) does the same with live events."""
    text: list[str] = []
    tools: list[ToolUse] = []
    error: str | None = None
    model: str | None = None
    notice: str | None = None
    done = False
    for ev in events:
        match ev["type"]:
            case "session":
                model = ev["model"]
            case "text":
                text.append(ev["text"])
            case "tool":
                tools.append(ToolUse(text=ev["text"], is_error=ev["is_error"]))
            case "notice":
                notice = ev["text"]
            case "done":
                done = True
                if ev["is_error"] and not error and ev["subtype"] == "error_max_turns":
                    error = OUT_OF_TURNS
            case "error":
                done = True
                error = ev["message"]
    return clip_answer(
        Answer(
            role="assistant",
            text="".join(text),
            tools=tools,
            error=error if done else INTERRUPTED,
            done=True,
            model=model,
            notice=notice,
        )
    )


def session_of(events: Iterable[ChatEvent]) -> str | None:
    """The CLI session to resume for the next question."""
    found = None
    for ev in events:
        if ev["type"] in ("session", "done"):
            found = as_session(ev["session_id"]) or found
    return found


def as_session(value: object) -> str | None:
    """Only a UUID ever becomes an argument of the CLI."""
    try:
        return str(uuid.UUID(str(value)))
    except ValueError:
        return None


def chat_title(question: str) -> str:
    """The first question, on one line."""
    line = " ".join(question.split())
    return line if len(line) <= MAX_TITLE else line[: MAX_TITLE - 1].rstrip() + "…"


def messages_to_drop(sizes: Sequence[tuple[str, int]], limit: int = MAX_CHAT_CHARS) -> int:
    """How many of the oldest messages (role, size) must go; always whole exchanges, never the last one."""
    total = sum(size for _, size in sizes)
    starts = [i for i, (role, _) in enumerate(sizes) if role == "user"]
    drop = 0
    for start in starts[1:]:
        if total <= limit:
            break
        total -= sum(size for _, size in sizes[drop:start])
        drop = start
    return drop
