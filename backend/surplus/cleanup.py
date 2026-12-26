"""Deletes old files that runs handed over (ADR 0058): the copies kept in a project's
`.surplus/runs/media/r<id>/`, and what is left in a run's own `/media` folder.

A folder goes only when Surplus knows the run it belongs to, the run is over, nothing happened to it for
`KEEP`, and all its questions are answered. Whatever is unclear stays. Reports are never touched.

Also deletes the clones of failed and cancelled runs, after `KEEP_CLONE` (ADR 0062). They may hold the only
copy of unfinished work, so they do not go at once. A finished run loses its clone when it ends
(`RunService._drive`). The packages installed in those clones, by far the largest part, go after an hour.
"""

from __future__ import annotations

import asyncio
import os
import re
import shutil
from collections.abc import Iterator
from datetime import datetime, timedelta
from pathlib import Path

import structlog

from surplus.clock import Clock
from surplus.db.models import RunRow
from surplus.files import MissingError, RefusedError, open_dir
from surplus.inbox import Inbox
from surplus.projects.registry import ProjectRegistry
from surplus.projects.repo import SURPLUS_DIR
from surplus.projects.service import NotFoundError
from surplus.runner.service import RunNotFoundError, RunService
from surplus.runner.state import TERMINAL

log = structlog.get_logger(__name__)

KEEP = timedelta(days=90)  # after the run's last change: its end, your merge or discard, or your rating
KEEP_CLONE = timedelta(days=7)
KEEP_PACKAGES = timedelta(hours=1)  # the end of a run may still be at work in its clone
EVERY = timedelta(hours=24)
_FOLDER_RE = re.compile(r"r([1-9]\d{0,8})")


def expired(row: RunRow, now: datetime, keep: timedelta = KEEP) -> bool:
    return row.state in TERMINAL and now - row.updated_at >= keep


def delete_packages(clone: Path) -> int:
    """Delete what `npm` and `uv` can install again; returns how many folders. Never through a link."""
    found: list[Path] = []
    for folder, names, _ in os.walk(clone):
        here = Path(folder)
        packages = [n for n in names if n == "node_modules" or (here / n / "pyvenv.cfg").is_file()]
        found += [here / n for n in packages if not (here / n).is_symlink()]
        names[:] = [n for n in names if n not in packages and n != ".git"]
    for path in found:
        shutil.rmtree(path, ignore_errors=True)
    return len(found)


class MediaCleanup:
    def __init__(self, clock: Clock, runs: RunService, inbox: Inbox, registry: ProjectRegistry) -> None:
        self.clock, self.runs, self.inbox, self.registry = clock, runs, inbox, registry
        self.last_at: datetime | None = None

    async def tick(self) -> None:
        """At daemon start, then once a day. Not stored: a pass with nothing to delete is cheap."""
        now = self.clock.now()
        if self.last_at is None or now - self.last_at >= EVERY:
            self.last_at = now  # before the work, so that a failure is retried tomorrow, not every tick
            await asyncio.to_thread(self.clean)

    def clean(self) -> list[int]:
        """One pass; returns the runs whose kept files were deleted."""
        deleted: list[int] = []
        for project in self.registry.rows(include_missing=False):
            try:
                deleted += self._clean_project(project.id)
            except MissingError:
                pass  # no run of this project handed anything over
            except (OSError, RefusedError, NotFoundError) as exc:  # e.g. the folder went away just now
                log.warning("cleanup.project_failed", project=project.id, error=str(exc))
        root = self.runs.paths.runs_dir
        names = os.listdir(root) if root.is_dir() else []
        for row in self._expired(names, keep=KEEP_CLONE):
            clone = self.runs.run_dir(row.id) / "repo"
            if clone.is_dir():
                shutil.rmtree(clone, ignore_errors=True)
                log.info("cleanup.clone_deleted", run=row.id, last_change=str(row.updated_at))
        for row in self._expired(names, keep=KEEP_PACKAGES):
            if n := delete_packages(self.runs.run_dir(row.id) / "repo"):
                log.info("cleanup.packages_deleted", run=row.id, folders=n)
        for row in self._expired(names):
            # Merged and discarded runs lost this folder at once; failed and cancelled ones still have it.
            shutil.rmtree(self.runs.run_dir(row.id) / "media", ignore_errors=True)
        return deleted

    def _clean_project(self, project_id: str) -> list[int]:
        deleted: list[int] = []
        # The project's folder may hold links that an agent committed: never follow one to what we delete.
        media = open_dir(self.runs.projects.folder(project_id).resolve(), (SURPLUS_DIR, "runs", "media"))
        try:
            for row in self._expired(os.listdir(media), project_id):
                try:
                    shutil.rmtree(f"r{row.id}", dir_fd=media)
                except OSError as exc:
                    log.warning("cleanup.run_failed", run=row.id, project=project_id, error=str(exc))
                    continue
                log.info(
                    "cleanup.media_deleted", run=row.id, project=project_id, last_change=str(row.updated_at)
                )
                deleted.append(row.id)
        finally:
            os.close(media)
        return deleted

    def _expired(
        self, names: list[str], project_id: str | None = None, keep: timedelta = KEEP
    ) -> Iterator[RunRow]:
        """The runs these folders belong to, if their files may go."""
        now = self.clock.now()
        for name in sorted(names):
            if not (m := _FOLDER_RE.fullmatch(name)):
                continue
            try:
                row = self.runs.get(int(m.group(1)))
            except RunNotFoundError:
                continue
            if project_id is not None and row.project_id != project_id:
                continue  # a number from another Surplus database
            if expired(row, now, keep) and not self.inbox.waits_for_answer(row):
                yield row
