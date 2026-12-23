"""Data export (ADR 0042): limit readings, the hourly usage split and runs, as CSV or JSON.

The row models are the allow-list: only the fields named here can leave the database. Token counts, session
ids, prompts, reports, error texts, and task titles (which may hold a request the user typed) are not in it,
and neither is the branch name, because it is made from the title.
"""

from __future__ import annotations

import csv
import io
import zipfile
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from datetime import datetime
from itertools import batched
from pathlib import Path

from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from surplus.collector.split import SeriesPoint
from surplus.db.models import LimitReadingRow, RunRow
from surplus.domain.models import ExportFormat

_CHUNK_ROWS = 1000


class ReadingExport(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    ts: datetime
    bucket: str
    used_pct: float
    resets_at: datetime | None
    source: str
    status: str | None


class SplitExport(BaseModel):
    """One hour, in % of that week's limit."""

    start: datetime
    manual_pct: float
    agent_pct: float
    invisible_pct: float


class RunExport(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: str
    task_id: str | None
    parent_run_id: int | None
    trigger: str
    mode: str
    model: str
    effort: str | None
    state: str
    exit_reason: str | None
    resolution: str | None
    created_at: datetime
    started_at: datetime | None
    ended_at: datetime | None
    max_turns: int
    num_turns: int | None
    timeout_minutes: int | None
    budget_pct: float | None
    spent_pct_est: float | None
    cap_five_hour_pct: float | None
    cap_weekly_pct: float | None
    commits: int
    verified_tests: str | None
    report_source: str | None


@dataclass(frozen=True)
class Table:
    name: str
    model: type[BaseModel]
    rows: Callable[[], Iterable[BaseModel]]


def export_name(now: datetime) -> str:
    return f"surplus-export-{now:%Y%m%d-%H%M%S}"


def encode(table: Table, fmt: ExportFormat) -> Iterator[bytes]:
    """The table as a complete CSV or JSON file, in chunks."""
    if fmt is ExportFormat.CSV:
        yield (",".join(table.model.model_fields) + "\r\n").encode()
        for batch in batched(table.rows(), _CHUNK_ROWS):
            buf = io.StringIO()
            csv.writer(buf).writerows(r.model_dump(mode="json").values() for r in batch)
            yield buf.getvalue().encode()
        return
    before = "[\n"
    for batch in batched(table.rows(), _CHUNK_ROWS):
        yield (before + ",\n".join(r.model_dump_json() for r in batch)).encode()
        before = ",\n"
    yield b"[]\n" if before == "[\n" else b"\n]\n"


class _Sink(io.RawIOBase):
    """Write-only and unseekable, so `zipfile` streams; `drain` hands over what was written so far."""

    def __init__(self) -> None:
        self._parts: list[bytes] = []

    def writable(self) -> bool:
        return True

    def write(self, data: bytes, /) -> int:  # type: ignore[override]
        self._parts.append(bytes(data))
        return len(data)

    def drain(self) -> bytes:
        out = b"".join(self._parts)
        self._parts.clear()
        return out


class Exporter:
    def __init__(self, sm: sessionmaker[Session], split: Callable[[], list[SeriesPoint]]) -> None:
        self.sm = sm
        self.tables = (
            Table("limit_readings", ReadingExport, self._readings),
            Table("usage_split_hourly", SplitExport, lambda: _split_rows(split())),
            Table("runs", RunExport, self._runs),
        )

    def _readings(self) -> Iterator[ReadingExport]:
        stmt = select(LimitReadingRow).order_by(LimitReadingRow.ts, LimitReadingRow.id)
        with self.sm() as session:
            for row in session.scalars(stmt.execution_options(yield_per=_CHUNK_ROWS)):
                yield ReadingExport.model_validate(row)

    def _runs(self) -> Iterator[RunExport]:
        columns = [getattr(RunRow, name) for name in RunExport.model_fields]
        with self.sm() as session:
            for row in session.execute(select(*columns).order_by(RunRow.id)):
                yield RunExport.model_validate(row)

    def write_folder(self, folder: Path, fmt: ExportFormat, force: bool = False) -> list[Path]:
        """Write one file per table. Raises `FileExistsError`, before writing anything, unless `force`."""
        targets = [(t, folder / f"{t.name}.{fmt.value}") for t in self.tables]
        if not force:
            for _, path in targets:
                if path.exists():
                    raise FileExistsError(f"{path} already exists")
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        for table, path in targets:
            with path.open("wb") as fh:
                fh.writelines(encode(table, fmt))
        return [path for _, path in targets]

    def stream_zip(self, name: str, fmt: ExportFormat, now: datetime) -> Iterator[bytes]:
        """A zip with the folder `name`, produced while it is sent: it is never whole in memory or on disk."""
        sink = _Sink()
        with zipfile.ZipFile(sink, "w") as archive:
            for table in self.tables:
                info = zipfile.ZipInfo(f"{name}/{table.name}.{fmt.value}", now.timetuple()[:6])
                info.compress_type = zipfile.ZIP_DEFLATED
                with archive.open(info, "w") as entry:
                    for chunk in encode(table, fmt):
                        entry.write(chunk)
                        if data := sink.drain():
                            yield data
        yield sink.drain()


def _split_rows(points: Iterable[SeriesPoint]) -> Iterator[SplitExport]:
    for p in points:
        yield SplitExport(
            start=p.start,
            manual_pct=round(p.manual, 4),
            agent_pct=round(p.agent, 4),
            invisible_pct=round(p.invisible, 4),
        )
