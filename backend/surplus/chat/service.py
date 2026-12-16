"""Run one help-chat turn with the official CLI on the host (ADR 0023).

The read-only guarantee is structural, not a prompt instruction:
- `--tools Read,Glob,Grep`: no Bash, Edit, Write, WebFetch, agents or MCP tools exist in the session;
- `--restricted`: the file tools are confined to the working directory (the Surplus repo) and the `--add-dir`
  folders (each project's `.surplus/`), and user, project and local settings files (allow rules, hooks) are
  ignored;
- `--permission-prompts none`: anything that would need approval is refused;
- the prompt goes in on stdin, so the question can never be read as a CLI flag.

Writes to project files happen only through the API, when the user applies a proposal in the UI.
The session is persisted (like `projects/assist.py`), so the collector counts its usage as the user's own.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import uuid
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import structlog

from surplus.chat.prompt import SYSTEM_PROMPT
from surplus.chat.stream import ChatEvent, ChatStreamState, handle_line

ChatModel = Literal["haiku", "sonnet", "opus"]
CHAT_TOOLS = "Read,Glob,Grep"
STDERR_TAIL = 500
log = structlog.get_logger(__name__)


# The chat runs on the user's own CLI login. A key or token that happens to be in Surplus's environment would
# bill or authenticate it differently (an API key, the agents' container token), so it never reaches the CLI.
DROPPED_ENV = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN")


def chat_env() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if k not in DROPPED_ENV}


class ChatBusyError(RuntimeError):
    pass


def default_repo() -> Path:
    """The source checkout this package runs from (`backend/surplus/chat/` → repo root)."""
    return Path(__file__).resolve().parents[3]


def chat_argv(
    claude_bin: str,
    model: ChatModel,
    session_id: uuid.UUID | None,
    read_dirs: Sequence[Path],
    max_turns: int,
) -> list[str]:
    argv = [
        claude_bin,
        "-p",
        "--output-format",
        "stream-json",
        "--verbose",
        "--include-partial-messages",
        "--restricted",
        "--tools",
        CHAT_TOOLS,
        "--permission-prompts",
        "none",
        "--strict-mcp-config",
        "--disable-slash-commands",
        "--model",
        model,
        "--max-turns",
        str(max_turns),
        "--name",
        "Surplus help chat",
        "--append-system-prompt",
        SYSTEM_PROMPT,
    ]
    if session_id is not None:
        argv += ["--resume", str(session_id)]
    for d in read_dirs:
        argv.append(f"--add-dir={d}")
    return argv


@dataclass
class ChatService:
    claude_bin: str
    repo: Path
    timeout_seconds: float = 600
    max_turns: int = 30

    def __post_init__(self) -> None:
        self._lock = asyncio.Lock()

    @property
    def available(self) -> str | None:
        """None when the chat can run, else why not."""
        if not (self.repo / "backend" / "surplus").is_dir():
            return f"the Surplus source repository was not found at {self.repo}"
        return None

    @property
    def busy(self) -> bool:
        return self._lock.locked()

    def read_dirs(self, meta_dirs: Sequence[Path]) -> list[Path]:
        """Project `.surplus/` folders to add, minus duplicates and folders inside the repo."""
        repo = self.repo.resolve()
        seen: set[Path] = set()
        out: list[Path] = []
        for d in meta_dirs:
            r = d.resolve()
            if r in seen or r.is_relative_to(repo) or not r.is_dir():
                continue
            seen.add(r)
            out.append(r)
        return out

    async def turn(
        self,
        message: str,
        model: ChatModel,
        session_id: uuid.UUID | None,
        meta_dirs: Sequence[Path] = (),
    ) -> AsyncIterator[ChatEvent]:
        """Stream one turn's events. Raises ChatBusyError before starting when another turn is running."""
        if self._lock.locked():
            raise ChatBusyError("Claude is still answering the previous question")
        async with self._lock:
            async for ev in self._run(message, model, session_id, self.read_dirs(meta_dirs)):
                yield ev

    async def _run(
        self, message: str, model: ChatModel, session_id: uuid.UUID | None, dirs: list[Path]
    ) -> AsyncIterator[ChatEvent]:
        argv = chat_argv(self.claude_bin, model, session_id, dirs, self.max_turns)
        log.info("chat.turn", model=model, resume=session_id is not None, read_dirs=len(dirs))
        try:
            proc = await asyncio.create_subprocess_exec(
                *argv,
                cwd=self.repo,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=chat_env(),
                limit=8 * 1024 * 1024,
            )
        except OSError as exc:
            yield {"type": "error", "message": f"could not start {self.claude_bin}: {exc}"}
            return
        assert proc.stdin is not None
        assert proc.stdout is not None
        assert proc.stderr is not None
        state = ChatStreamState(repo=str(self.repo))
        stderr_task = asyncio.create_task(proc.stderr.read())
        try:
            proc.stdin.write(message.encode())
            await proc.stdin.drain()
            proc.stdin.close()
            async with asyncio.timeout(self.timeout_seconds):
                async for line in proc.stdout:
                    for ev in handle_line(state, line):
                        yield ev
                await proc.wait()
        except TimeoutError:
            yield {"type": "error", "message": f"no answer within {self.timeout_seconds:.0f} s; stopped"}
        finally:
            # Also reached when the browser disconnects mid-answer: never leave the CLI running.
            if proc.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    proc.kill()
                await proc.wait()
            err = await stderr_task
        if not state.finished:
            tail = err.decode(errors="replace").strip()[-STDERR_TAIL:]
            detail = f": {tail}" if tail else ""
            msg = f"claude exited with {proc.returncode} before answering{detail}"
            yield {"type": "error", "message": msg}
        log.info(
            "chat.turn_done",
            model=model,
            session=state.session_id,
            finished=state.finished,
            is_error=state.is_error,
            returncode=proc.returncode,
        )
