"""Data export (ADR 0042): `surplus export` and GET /api/export."""

from __future__ import annotations

import csv
import io
import json
import zipfile
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker
from typer.testing import CliRunner

from surplus.api.app import create_app
from surplus.api.auth import load_or_create_token
from surplus.cli import app as cli
from surplus.clock import FakeClock
from surplus.collector.reset_watcher import weekly_windows
from surplus.collector.service import Collector
from surplus.collector.store import insert_events, insert_readings, insert_snapshot
from surplus.config import Paths, Settings
from surplus.db.models import RunRow
from surplus.domain.events import EventBus
from surplus.domain.models import (
    SEVEN_DAY,
    ExportFormat,
    LimitReading,
    ReadingSource,
    SurfaceShare,
    TokenCounts,
    UsageEvent,
    UsageSnapshot,
    UsageSourceKind,
)
from surplus.export import Exporter

WEEK = timedelta(days=7)
HOUR = timedelta(hours=1)
RESET = datetime(2026, 11, 27, 9, 0, tzinfo=UTC)  # of the current week; conftest's T0 is 2026-11-25 20:00
START = RESET - WEEK
SECRET = "SECRET-do-not-export"
FILES = ["limit_readings", "usage_split_hourly", "runs"]


def event(msg: str, ts: datetime, agent: bool = False, output: int = 100) -> UsageEvent:
    return UsageEvent(
        message_id=f"{SECRET}-{msg}",
        ts=ts,
        source=UsageSourceKind.AGENT if agent else UsageSourceKind.CC_LOG,
        session_id=f"{SECRET}-session",
        model="claude-opus-5-5",
        tokens=TokenCounts(output=output),
        is_agent=agent,
    )


def snapshot(ts: datetime, reset: datetime, code: float, chat: float) -> UsageSnapshot:
    return UsageSnapshot(
        ts=ts,
        subscription_type="max",
        readings=[
            LimitReading(
                ts=ts,
                bucket=SEVEN_DAY,
                used_pct=code + chat,
                resets_at=reset,
                source=ReadingSource.PROBE,
            )
        ],
        weekly_breakdown=[
            SurfaceShare(key="claude_code", display_name="Claude Code", pct_of_limit=code),
            SurfaceShare(key="chat", display_name="Chat", pct_of_limit=chat),
        ],
    )


@pytest.fixture
def data(sm: sessionmaker[Session]) -> sessionmaker[Session]:
    """Two recorded weeks and one run whose free-text fields all hold a secret."""
    last_week = START - WEEK
    with sm.begin() as s:
        insert_events(
            s,
            [
                event("a", last_week + HOUR),
                event("b", last_week + 5 * HOUR, agent=True, output=300),
                event("c", START + 2 * HOUR),
            ],
        )
        insert_snapshot(s, snapshot(last_week + 6 * HOUR, START, code=40, chat=10))
        insert_snapshot(s, snapshot(START + 3 * HOUR, RESET, code=8, chat=2))
        s.add(
            RunRow(
                project_id="demo",
                task_id="T-001",
                task_title=SECRET,
                state="finished",
                exit_reason="completed",
                model="opus",
                max_turns=40,
                branch=f"surplus/T-001-{SECRET}",
                base_branch=SECRET,
                container=SECRET,
                session_id=SECRET,
                report_json=json.dumps({"summary": SECRET}),
                report_path=SECRET,
                error=SECRET,
                spent_pct_est=3.5,
                created_at=START,
                updated_at=START,
            )
        )
    return sm


@pytest.fixture
def collector(data: sessionmaker[Session], paths: Paths, clock: FakeClock) -> Collector:
    return Collector(data, paths, Settings(), clock, EventBus())


@pytest.fixture
def client(data: sessionmaker[Session], paths: Paths, clock: FakeClock) -> Iterator[TestClient]:
    app = create_app(paths, Settings(), clock, background=False)
    with TestClient(app, base_url="http://127.0.0.1:8765") as c:
        yield c


def test_weekly_windows() -> None:
    at = START + HOUR
    week, before = (START, RESET), (START - WEEK, START)
    assert weekly_windows([]) == []
    # The same reset again, with jitter, is one window; a passed reset (idle status line) is ignored.
    jitter = timedelta(seconds=1)
    assert weekly_windows([(at, RESET + jitter), (at, START), (at, RESET)]) == [week]
    assert weekly_windows([(at - WEEK, START), (at, RESET)]) == [before, week]
    # An early reset ends the old window where the new one starts.
    moved = START + 2 * timedelta(days=1)
    assert weekly_windows([(at, RESET), (moved + HOUR, moved + WEEK)]) == [
        (START, moved),
        (moved, moved + WEEK),
    ]
    # Moved back: the later report replaces the window.
    assert weekly_windows([(at, RESET), (at + HOUR, RESET - HOUR)]) == [(START - HOUR, RESET - HOUR)]


def test_split_history_covers_every_recorded_week(collector: Collector) -> None:
    points = collector.split_history()
    starts = [p.start for p in points]
    assert starts == sorted(set(starts))
    old = [p for p in points if p.start < START]
    assert len(old) == 168 and old[0].start == START - WEEK
    by_start = {p.start: p for p in points}
    assert by_start[START - WEEK + HOUR].manual == pytest.approx(10)  # 1 of 4 parts of 40%
    assert by_start[START - WEEK + 5 * HOUR].agent == pytest.approx(30)
    assert by_start[START - WEEK + 6 * HOUR].invisible == pytest.approx(10)
    assert [p for p in points if p.start >= START] == collector.week_series()  # what the dashboard shows


def test_split_history_after_an_early_reset(
    collector: Collector, data: sessionmaker[Session], clock: FakeClock
) -> None:
    """The reset moves to half past an hour: no hour is lost or listed twice."""
    moved = START + timedelta(days=2, minutes=30)
    with data.begin() as s:
        insert_events(s, [event("d", moved - timedelta(minutes=10)), event("e", moved + HOUR)])
        insert_snapshot(s, snapshot(moved + 2 * HOUR, moved + WEEK, code=1, chat=0))
    points = [p for p in collector.split_history() if p.start >= START]
    starts = [p.start for p in points]
    assert starts == sorted(set(starts)) and moved in starts
    assert sum(p.manual for p in points if p.start < moved) == pytest.approx(8)
    assert sum(p.manual for p in points if p.start >= moved) == pytest.approx(1)


def test_weeks_without_a_breakdown_are_left_out(
    sm: sessionmaker[Session], paths: Paths, clock: FakeClock
) -> None:
    with sm.begin() as s:
        insert_readings(s, snapshot(START + HOUR, RESET, 5, 0).readings)
        insert_events(s, [event("a", START + HOUR)])
    assert Collector(sm, paths, Settings(), clock, EventBus()).split_history() == []


@pytest.mark.parametrize("fmt", list(ExportFormat))
def test_folder(collector: Collector, tmp_path: Path, fmt: ExportFormat) -> None:
    folder = tmp_path / "out" / "export"
    exporter = Exporter(collector.sm, collector.split_history)
    written = exporter.write_folder(folder, fmt)
    assert [p.name for p in written] == [f"{n}.{fmt.value}" for n in FILES]
    texts = [p.read_text() for p in written]
    assert SECRET not in "".join(texts)
    if fmt is ExportFormat.CSV:
        readings, split, runs = (list(csv.DictReader(io.StringIO(t))) for t in texts)
        assert runs[0]["num_turns"] == "" and float(runs[0]["spent_pct_est"]) == 3.5
    else:
        readings, split, runs = (json.loads(t) for t in texts)
        assert runs[0]["num_turns"] is None and runs[0]["spent_pct_est"] == 3.5
    assert [r["ts"] for r in readings] == ["2026-11-13T15:00:00Z", "2026-11-20T12:00:00Z"]
    assert readings[1]["resets_at"] == "2026-11-27T09:00:00Z" and float(readings[1]["used_pct"]) == 10
    assert len(split) == len(collector.split_history())
    assert (runs[0]["project_id"], runs[0]["task_id"]) == ("demo", "T-001")
    # No column for anything that can hold a token, a prompt or free text.
    banned = ("tok", "title", "branch", "session", "report_json", "path", "error", "container")
    assert not [c for row in (readings[0], split[0], runs[0]) for c in row if any(b in c for b in banned)]


def test_folder_is_not_overwritten(collector: Collector, tmp_path: Path) -> None:
    exporter = Exporter(collector.sm, collector.split_history)
    mine = tmp_path / "runs.csv"
    mine.write_text("mine")
    with pytest.raises(FileExistsError):
        exporter.write_folder(tmp_path, ExportFormat.CSV)
    assert mine.read_text() == "mine" and not (tmp_path / "limit_readings.csv").exists()
    exporter.write_folder(tmp_path, ExportFormat.CSV, force=True)
    assert mine.read_text().startswith("id,project_id,")


def test_empty_database(sm: sessionmaker[Session], tmp_path: Path) -> None:
    exporter = Exporter(sm, lambda: [])
    assert [json.loads(p.read_text()) for p in exporter.write_folder(tmp_path, ExportFormat.JSON)] == [[]] * 3
    csvs = exporter.write_folder(tmp_path, ExportFormat.CSV)
    assert csvs[1].read_text().splitlines() == ["start,manual_pct,agent_pct,invisible_pct"]


def test_large_tables_are_streamed(sm: sessionmaker[Session], clock: FakeClock) -> None:
    reading = LimitReading(
        ts=START, bucket=SEVEN_DAY, used_pct=1, resets_at=RESET, source=ReadingSource.PROBE
    )
    with sm.begin() as s:
        insert_readings(
            s, [reading.model_copy(update={"ts": START + timedelta(seconds=i)}) for i in range(2500)]
        )
    chunks = list(Exporter(sm, lambda: []).stream_zip("x", ExportFormat.JSON, clock.now()))
    assert len(chunks) > 3
    with zipfile.ZipFile(io.BytesIO(b"".join(chunks))) as z:
        assert z.testzip() is None
        assert len(json.loads(z.read("x/limit_readings.json"))) == 2500


def test_api_needs_sign_in(client: TestClient) -> None:
    assert client.get("/api/export").status_code == 401


@pytest.mark.parametrize("fmt", list(ExportFormat))
def test_api_zip_equals_the_folder(
    client: TestClient, collector: Collector, paths: Paths, tmp_path: Path, fmt: ExportFormat
) -> None:
    auth = {"Authorization": f"Bearer {load_or_create_token(paths.api_token_file)}"}
    r = client.get("/api/export", params={"format": fmt.value}, headers=auth)
    assert r.status_code == 200 and r.headers["content-type"] == "application/zip"
    assert 'filename="surplus-export-20261125-200000.zip"' in r.headers["content-disposition"]
    assert "content-length" not in r.headers  # streamed
    files = Exporter(collector.sm, collector.split_history).write_folder(tmp_path / "f", fmt)
    with zipfile.ZipFile(io.BytesIO(r.content)) as z:
        assert z.testzip() is None
        assert {n: z.read(n) for n in z.namelist()} == {
            f"surplus-export-20261125-200000/{p.name}": p.read_bytes() for p in files
        }
    assert client.get("/api/export", params={"format": "xml"}, headers=auth).status_code == 422


def test_cli(
    data: sessionmaker[Session], paths: Paths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SURPLUS_DATA_DIR", str(paths.data_dir))
    monkeypatch.setenv("SURPLUS_CONFIG_DIR", str(paths.config_dir))
    monkeypatch.chdir(tmp_path)
    run = CliRunner()
    res = run.invoke(cli, ["export", "mine", "--format", "json"])
    assert res.exit_code == 0, res.output
    assert sorted(p.stem for p in (tmp_path / "mine").iterdir()) == sorted(FILES)
    res = run.invoke(cli, ["export", "mine", "--format", "json"])
    assert res.exit_code == 1 and "already exists" in res.output
    assert run.invoke(cli, ["export", "mine", "--format", "json", "--force"]).exit_code == 0
    assert run.invoke(cli, ["export"]).exit_code == 0
    assert len(list(tmp_path.glob("surplus-export-*/*.csv"))) == 3


def test_cli_without_data(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SURPLUS_DATA_DIR", str(tmp_path / "none"))
    res = CliRunner().invoke(cli, ["export", str(tmp_path / "out")])
    assert res.exit_code == 1 and "No data yet" in res.output
    assert not (tmp_path / "out").exists()
