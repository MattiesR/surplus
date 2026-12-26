"""Surplus restarts itself when its own committed code changed (ADR 0061).

Its own small loop, next to the collector's:
1. notice new committed code (`source.new_code`); from then on `RunService` and the dispatcher start no run;
2. check in a separate process that this code can start (`startcheck`), so a broken merge never stops Surplus;
3. wait until agent runs, merges and chat answers have ended;
4. ask systemd for the restart, at most once per code version.

Only as the systemd service (`SURPLUS_SERVICE`, set in the unit): nothing would start a `surplus serve` in a
terminal again, so that one only says that it needs a restart.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import shutil
import signal
import sys
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

import structlog
from sqlalchemy.orm import Session, sessionmaker

from surplus import install
from surplus.chat.service import ChatService
from surplus.clock import Clock
from surplus.db.models import SettingRow
from surplus.domain.events import Event, EventBus
from surplus.runner.service import RunService
from surplus.source import NewCode, RunningSource

log = structlog.get_logger(__name__)
TICK_SECONDS = 15.0
CHECK_SECONDS = 300.0  # new packages may have to be downloaded first
RECHECK_EVERY = timedelta(minutes=10)  # a failed check may have been a missing connection
RESTART_WITHIN = timedelta(minutes=2)  # still running this long after asking systemd: it did not work
RESTARTED_KEY = "self_restarts"  # code versions Surplus already restarted for, oldest first
KEEP_VERSIONS = 100

CheckFn = Callable[[Path, bool], Awaitable[str | None]]


def is_service() -> bool:
    return bool(os.environ.get("SURPLUS_SERVICE"))


def check_argv(new_packages: bool) -> list[str]:
    """With new packages the check gets its own temporary environment: the service installs them only at its
    start, and installing them here would change the packages under the running server."""
    python = ["-P", "-m", "surplus.startcheck"]
    uv = shutil.which("uv") if new_packages and install.service_installs_packages() else None
    return [uv, "run", "--isolated", "--frozen", "python", *python] if uv else [sys.executable, *python]


async def run_check(argv: list[str], cwd: Path, timeout: float = CHECK_SECONDS) -> str | None:
    """None when the new code can start, else the reason in one line."""
    try:
        proc = await asyncio.create_subprocess_exec(
            *argv,
            cwd=cwd,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=True,  # uv starts Python as its child: end both
        )
    except OSError as exc:
        return f"the check could not run: {exc}"
    try:
        _, err = await asyncio.wait_for(proc.communicate(), timeout)
    except TimeoutError:
        return f"the check took longer than {timeout:.0f} seconds"
    finally:
        if proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(proc.pid, signal.SIGKILL)
            await proc.wait()
    if proc.returncode == 0:
        return None
    lines = [line.strip() for line in err.decode(errors="replace").splitlines() if line.strip()]
    log.warning("self_restart.check_output", returncode=proc.returncode, stderr=lines[-30:])
    return lines[-1][:300] if lines else f"the check ended with exit code {proc.returncode}"


async def check_new_code(root: Path, new_packages: bool) -> str | None:
    return await run_check(check_argv(new_packages), root)


@dataclass(frozen=True)
class RestartNote:
    """What the dashboard says while the server is older than its source files."""

    service: bool
    blocks_runs: bool
    automatic: bool
    waiting_for: list[str]
    problem: str | None


@dataclass(frozen=True)
class _Outcome:
    """The last thing learned about one code version."""

    version: str
    at: datetime
    failed_check: str | None = None  # None: it can start
    refused: str | None = None  # why there is no automatic restart, whatever the check says


class SelfRestart:
    def __init__(
        self,
        sm: sessionmaker[Session],
        clock: Clock,
        bus: EventBus,
        source: RunningSource,
        runs: RunService,
        chat: ChatService,
        check: CheckFn = check_new_code,
    ) -> None:
        self.sm, self.clock, self.bus = sm, clock, bus
        self.source, self.runs, self.chat = source, runs, chat
        self._check = check
        self._outcome: _Outcome | None = None
        self._asked_at: datetime | None = None

    async def run_forever(self) -> None:
        while True:
            try:
                await self.tick()
            except Exception:
                log.exception("self_restart.tick_failed")
            await asyncio.sleep(TICK_SECONDS)

    # ------------------------------------------------------------------ what others may know

    def waiting_for(self) -> list[str]:
        return [*self.runs.busy(), *(["a chat answer"] if self.chat.busy else [])]

    def _problem(self, new: NewCode) -> str | None:
        if new.uncommitted:
            names = ", ".join(new.uncommitted[:3]) + (" and more" if len(new.uncommitted) > 3 else "")
            return f"these files have changes that are not committed: {names}"
        o = self._outcome
        if o is None or o.version != new.version:
            return None
        return o.refused or (o.failed_check and f"the new code cannot start: {o.failed_check}")

    def note(self) -> RestartNote | None:
        new, service = self.source.new_code(), is_service()
        if new is None:
            return RestartNote(service, False, False, [], None) if self.source.changed() else None
        problem = self._problem(new) if service else None
        return RestartNote(service, True, service and problem is None, self.waiting_for(), problem)

    def block_reason(self) -> str | None:
        """Why no agent run may start now, or None."""
        new = self.source.new_code()
        if new is None:
            return None
        if not is_service():
            return "Surplus's own code changed: stop `surplus serve` and start it again first"
        if problem := self._problem(new):
            return f"Surplus's own code changed, but Surplus could not restart by itself: {problem}"
        return "Surplus's own code changed: runs start again after Surplus has restarted by itself"

    # ------------------------------------------------------------------ the loop

    def _learned(self, outcome: _Outcome) -> None:
        self._outcome = outcome
        self.bus.publish(Event("status.updated", {}))

    async def tick(self) -> None:
        now = self.clock.now()
        if self._asked_at is not None:
            if now - self._asked_at < RESTART_WITHIN:
                return
            self._gave_up("systemd did not restart Surplus")
        if not is_service():
            return
        new = await asyncio.to_thread(self.source.new_code)
        if new is None or new.uncommitted:
            return
        known = self._outcome if self._outcome and self._outcome.version == new.version else None
        if known is None and new.version in self._restarted_for():
            refused = "it already restarted once for this version of the code"
            log.warning("self_restart.refused", version=new.version, reason=refused)
            self._learned(_Outcome(new.version, now, refused=refused))
            return
        if known is not None and (
            known.refused or (known.failed_check and timedelta(0) <= now - known.at < RECHECK_EVERY)
        ):
            return
        if known is None or known.failed_check:
            failed = await self._check(self.source.root, new.new_packages)
            log.info("self_restart.checked", version=new.version, problem=failed, packages=new.new_packages)
            if await asyncio.to_thread(self.source.new_code) != new:
                return  # another merge came in between: this answer may be about either
            self._learned(_Outcome(new.version, now, failed_check=failed))
            if failed:
                return
        # From here to `restarting` nothing awaits, so no run, merge or answer can begin in between.
        if waiting := self.waiting_for():
            log.info("self_restart.waits", version=new.version, waiting_for=waiting)
            return
        self.runs.restarting = self.chat.restarting = True
        self._asked_at = now
        await self._restart(new.version)

    async def _restart(self, version: str) -> None:
        try:
            self._remember(version)  # first, so that a crash cannot repeat it
            log.info("self_restart.restarting", version=version)
            res = await asyncio.to_thread(install.systemctl, "--no-block", "restart", install.UNIT_NAME)
            # Below 0: systemd already stops this service, and with it the `systemctl` it started. If that is
            # not so after all, `RESTART_WITHIN` finds out.
            problem = (
                res.stderr.strip()[-300:] or f"exit code {res.returncode}" if res.returncode > 0 else None
            )
        except Exception as exc:
            log.exception("self_restart.failed")
            problem = str(exc)[:300]
        if problem:
            self._gave_up(f"systemctl failed: {problem}")

    def _gave_up(self, why: str) -> None:
        """The old server goes on; the user has to restart it."""
        self._asked_at = None
        self.runs.restarting = self.chat.restarting = False
        log.warning("self_restart.gave_up", reason=why)
        if self._outcome is not None:
            self._learned(_Outcome(self._outcome.version, self.clock.now(), refused=why))

    def _restarted_for(self) -> list[str]:
        with self.sm() as session:
            row = session.get(SettingRow, RESTARTED_KEY)
            return list(json.loads(row.value_json)) if row is not None else []

    def _remember(self, version: str) -> None:
        value = json.dumps([*self._restarted_for(), version][-KEEP_VERSIONS:])
        with self.sm.begin() as session:
            row = session.get(SettingRow, RESTARTED_KEY)
            if row is None:
                session.add(SettingRow(key=RESTARTED_KEY, value_json=value))
            else:
                row.value_json = value
