"""Run one help-chat turn with the official CLI on the host (ADR 0023).

The read-only guarantee is structural, not a prompt instruction:
- `--tools Read,Glob,Grep`: no Bash, Edit, Write, WebFetch, agents or MCP tools exist in the session;
- `--restricted`: the file tools are confined to the working directory (the Surplus repo) and the `--add-dir`
  folders (each project's `.surplus/`, and the source code of the project the chat is about), and user,
  project and local settings files (allow rules, hooks) are ignored;
- `--settings` denies secret files such as `.env`, keys and `.git` in all of them (`source.py`, ADR 0050);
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
from collections.abc import AsyncGenerator, AsyncIterator, Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

import structlog

from surplus.chat.prompt import SYSTEM_PROMPT
from surplus.chat.source import deny_settings, source_problem
from surplus.chat.stream import SESSION_MISSING, ChatEvent, ChatStreamState, handle_line

ChatModel = Literal["haiku", "sonnet", "opus"]
SaveFn = Callable[[Sequence[ChatEvent], bool], None]  # the events so far, and whether the turn has ended
CHAT_TOOLS = "Read,Glob,Grep"
STDERR_TAIL = 500
CONTINUED_NOTICE = (
    "The Claude Code session of this chat no longer exists, so Claude continues from the messages above. "
    "It no longer has the files it read earlier."
)
SESSION_GONE_ERROR = "The Claude Code session of this chat no longer exists. Start a new chat."
RESTARTING = "Surplus is restarting to use its new code. Ask again in a moment."
SEEN_GRACE_SECONDS = 4.0  # time for an open page to say it showed the answer
SAVE_SECONDS = 3.0  # how often a running answer is stored, so a crash loses little of it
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
        "--settings",
        deny_settings(),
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
class ChatTurn:
    """One question's answer, kept by the server so a phone can lose its connection and pick it up again."""

    id: str = field(default_factory=lambda: str(uuid.uuid4()))
    chat_id: str = ""  # the stored chat it belongs to (ADR 0049)
    events: list[ChatEvent] = field(default_factory=list)
    done: bool = False
    seen: bool = False
    _changed: asyncio.Event = field(default_factory=asyncio.Event)

    @property
    def text(self) -> str:
        return "".join(e["text"] for e in self.events if e["type"] == "text")

    def _wake(self) -> None:
        self._changed.set()
        self._changed = asyncio.Event()

    def add(self, event: ChatEvent) -> None:
        self.events.append(event)
        self._wake()

    def finish(self) -> None:
        self.done = True
        self._wake()

    async def follow(self) -> AsyncIterator[ChatEvent]:
        """Every event from the start, then live until the answer ends."""
        i = 0
        while True:
            while i < len(self.events):
                yield self.events[i]
                i += 1
            if self.done:
                return
            await self._changed.wait()


@dataclass
class ChatService:
    claude_bin: str
    repo: Path
    timeout_seconds: float = 600
    max_turns: int = 30
    on_unseen: Callable[[ChatTurn], None] | None = None  # an answer finished and no page showed it

    def __post_init__(self) -> None:
        self._lock = asyncio.Lock()
        self._task: asyncio.Task[None] | None = None
        self._save: SaveFn | None = None
        self.restarting = False  # Surplus asked for its own restart (ADR 0061)
        self.current: ChatTurn | None = None  # the running or last turn, with its events; in memory only

    @property
    def available(self) -> str | None:
        """None when the chat can run, else why not."""
        if not (self.repo / "backend" / "surplus").is_dir():
            return f"the Surplus source repository was not found at {self.repo}"
        return None

    @property
    def busy(self) -> bool:
        return self._lock.locked() or (self._task is not None and not self._task.done())

    def start(
        self,
        message: str,
        model: ChatModel,
        session_id: uuid.UUID | None,
        folders: Sequence[Path] = (),
        restart_message: str | None = None,
        chat_id: str = "",
        save: SaveFn | None = None,
    ) -> ChatTurn:
        """Answer in the background: the turn outlives the request (ADR 0035). `stop` ends it early.

        `restart_message` is asked in a new session when the CLI no longer has `session_id`.
        `save` stores the events so far: now and then while the answer runs, and once when it has ended.
        """
        if self.restarting:
            raise ChatBusyError(RESTARTING)
        if self.busy:
            raise ChatBusyError("Claude is still answering the previous question")
        turn = self.current = ChatTurn(chat_id=chat_id)
        self._save = save
        events = self.turn(message, model, session_id, folders, restart_message)
        self._task = asyncio.create_task(self._drive(turn, events))
        return turn

    def running_in(self, chat_id: str) -> ChatTurn | None:
        """The turn that is answering in this chat now."""
        turn = self.current
        return turn if turn is not None and not turn.done and turn.chat_id == chat_id else None

    def _store(self, turn: ChatTurn, ended: bool) -> None:
        """The history must never cost the user the answer itself."""
        if self._save is None:
            return
        try:
            self._save(turn.events, ended)
        except Exception:
            log.exception("chat.save_failed", chat=turn.chat_id)

    def _end(self, turn: ChatTurn) -> None:
        self._store(turn, ended=True)
        turn.finish()

    async def _drive(self, turn: ChatTurn, events: AsyncGenerator[ChatEvent]) -> None:
        now = asyncio.get_running_loop().time
        saved = now()
        try:
            async with contextlib.aclosing(events):
                async for ev in events:
                    turn.add(ev)
                    if now() - saved >= SAVE_SECONDS:
                        self._store(turn, ended=False)
                        saved = now()
        except asyncio.CancelledError:
            turn.seen = True  # the user stopped it, or Surplus is shutting down: nothing to announce
            turn.add({"type": "error", "message": "Stopped."})
            raise
        except Exception:
            log.exception("chat.turn_failed")
            turn.add({"type": "error", "message": "The answer failed; see the Surplus log."})
        finally:
            self._end(turn)
        asyncio.get_running_loop().call_later(SEEN_GRACE_SECONDS, self._announce, turn)

    def _announce(self, turn: ChatTurn) -> None:
        if not turn.seen and self.on_unseen is not None:
            self.on_unseen(turn)

    async def stop(self) -> None:
        """Stop the running answer, if any, and wait until its CLI is gone."""
        if self._task is not None and not self._task.done():
            self._task.cancel()
            await asyncio.wait([self._task])
            if self.current is not None and not self.current.done:  # cancelled before it began
                self.current.seen = True
                self.current.add({"type": "error", "message": "Stopped."})
                self._end(self.current)

    def read_dirs(self, folders: Sequence[Path]) -> list[Path]:
        """Folders to add to the working directory, minus duplicates and folders inside the repo."""
        repo = self.repo.resolve()
        seen: set[Path] = set()
        out: list[Path] = []
        for d in folders:
            r = d.resolve()
            # os.path.isdir: a folder without permission is skipped, it must not stop the chat.
            if r in seen or r.is_relative_to(repo) or not os.path.isdir(r):
                continue
            seen.add(r)
            out.append(r)
        return out

    def source_problem(self, folder: Path, folders: Sequence[Path], refusal: str | None) -> str | None:
        """Why a turn that is given these `folders` cannot read the source code in `folder`, or None."""
        return source_problem(folder, [self.repo.resolve(), *self.read_dirs(folders)], refusal)

    async def turn(
        self,
        message: str,
        model: ChatModel,
        session_id: uuid.UUID | None,
        folders: Sequence[Path] = (),
        restart_message: str | None = None,
    ) -> AsyncGenerator[ChatEvent]:
        """Stream one turn's events. Raises ChatBusyError before starting when another turn is running.

        `restart_message` is the question with the conversation so far as text. It is asked in a new session
        when the CLI no longer has `session_id`: it deletes old ones, and finds none after the repo has moved.
        """
        if self._lock.locked():
            raise ChatBusyError("Claude is still answering the previous question")
        async with self._lock:
            dirs = self.read_dirs(folders)
            missing = False
            async with contextlib.aclosing(self._run(message, model, session_id, dirs)) as events:
                async for ev in events:
                    if ev["type"] == "session_missing":
                        missing = True
                    else:
                        yield ev
            if not missing:
                return
            log.info("chat.session_missing", session=str(session_id), restart=restart_message is not None)
            if restart_message is None:
                yield {"type": "error", "message": SESSION_GONE_ERROR}
                return
            yield {"type": "notice", "text": CONTINUED_NOTICE}
            async with contextlib.aclosing(self._run(restart_message, model, None, dirs)) as events:
                async for ev in events:
                    yield ev

    async def _run(
        self, message: str, model: ChatModel, session_id: uuid.UUID | None, dirs: list[Path]
    ) -> AsyncGenerator[ChatEvent]:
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
            # A CLI that stops before it reads the question says why in its output, handled below.
            with contextlib.suppress(BrokenPipeError, ConnectionResetError):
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
            # Also reached when the turn is stopped: never leave the CLI running.
            if proc.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    proc.kill()
                await proc.wait()
            err = await stderr_task
        if not state.finished:
            tail = err.decode(errors="replace").strip()[-STDERR_TAIL:]
            detail = f": {tail}" if tail else ""
            msg = f"claude exited with {proc.returncode} before answering{detail}"
            if session_id is not None and SESSION_MISSING in tail:  # a CLI that writes no result for it
                yield {"type": "session_missing"}
            else:
                yield {"type": "error", "message": msg}
        log.info(
            "chat.turn_done",
            model=model,
            session=state.session_id,
            finished=state.finished,
            is_error=state.is_error,
            returncode=proc.returncode,
        )
