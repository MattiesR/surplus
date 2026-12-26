"""Re-index projects when their files change on disk, e.g. in the user's own editor (plan §4.1).

DoD (Phase 2): an external edit shows up in the UI within 2 s. watchfiles debounces for 200 ms; the event
bus then pushes `project.changed` over SSE and the UI refetches.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
from pathlib import Path

import structlog
from watchfiles import Change, awatch

from surplus.projects import references
from surplus.projects.registry import ProjectRegistry

log = structlog.get_logger(__name__)

DEBOUNCE_MS = 200


def relevant(change: Change, path: str) -> bool:
    name = os.path.basename(path)
    if name.startswith(".") and name != ".surplus":  # our own temp files, editor swap files
        return False
    return name.endswith(".md") or name == ".surplus" or change == Change.deleted


class ProjectWatcher:
    def __init__(self, registry: ProjectRegistry, force_polling: bool | None = None) -> None:
        self.registry = registry
        env = os.environ.get("SURPLUS_WATCH_POLL")
        self.force_polling = force_polling if force_polling is not None else (env == "1")
        self._restart = asyncio.Event()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._dirs: list[Path] = []

    def restart(self) -> None:
        """Call after a project is added, from any thread. Only a folder that is not watched yet needs it."""
        if self._loop is not None and self.registry.watched_dirs() != self._dirs:
            self._loop.call_soon_threadsafe(self._restart.set)

    async def run_forever(self) -> None:
        self._loop = asyncio.get_running_loop()
        while True:
            self._restart.clear()
            self._dirs = dirs = self.registry.watched_dirs()
            if not dirs:
                # Nothing to watch yet (the projects root does not exist): check again later.
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(self._restart.wait(), timeout=30)
                continue
            # What changed while nothing was watched. The task begins once `awatch` waits, so when it watches.
            missed = asyncio.create_task(asyncio.to_thread(self.registry.scan_all))
            try:
                async for changes in awatch(
                    *dirs,
                    debounce=DEBOUNCE_MS,
                    step=50,
                    stop_event=self._restart,
                    force_polling=self.force_polling,
                    poll_delay_ms=300,
                    recursive=True,
                ):
                    await asyncio.to_thread(self._handle, changes)
            except Exception:
                log.exception("watcher.failed")
                await asyncio.sleep(5)
            finally:
                await asyncio.gather(missed, return_exceptions=True)

    def _handle(self, changes: set[tuple[Change, str]]) -> None:
        owners: set[Path] = set()
        with_references: set[Path] = set()
        new_root_folder = False
        for change, raw in changes:
            if (project := references.project_of(Path(raw))) is not None:
                with_references.add(project)
                continue
            if not relevant(change, raw):
                continue
            path = Path(raw)
            owner = self.registry.owner_of(path)
            if owner is not None:
                owners.add(owner)
            elif path.parent == self.registry.root or path == self.registry.root:
                new_root_folder = True
        for owner in owners:
            self.registry.index(owner)
        for owner in with_references:
            self.registry.references_changed(owner)
        if new_root_folder:
            self.registry.scan_all()
