"""How full each week got (ADR 0047): the pure grouping, the split and GET /api/insights/utilisation."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from surplus.api.app import create_app
from surplus.api.auth import load_or_create_token
from surplus.clock import FakeClock
from surplus.collector.split import Split
from surplus.collector.store import insert_events, insert_readings, insert_snapshot
from surplus.config import Paths, Settings
from surplus.domain.models import (
    SEVEN_DAY,
    LimitReading,
    ReadingSource,
    SurfaceShare,
    TokenCounts,
    UsageEvent,
    UsageSnapshot,
    UsageSourceKind,
)
from surplus.utilisation import WeeklyReading, average_used, scaled_split, week_use

from conftest import T0

WEEK = timedelta(days=7)
DAY = timedelta(days=1)
HOUR = timedelta(hours=1)
RESET = datetime(2026, 11, 27, 9, 0, tzinfo=UTC)  # of the current week; T0 is 2026-11-25 20:00
START = RESET - WEEK


def read(ts: datetime, used: float, reset: datetime) -> WeeklyReading:
    return WeeklyReading(ts, used, reset)


def test_a_week_is_as_full_as_its_highest_reading() -> None:
    weeks = week_use(
        [
            read(START - WEEK + DAY, 20, START),
            read(START - HOUR, 83, START + timedelta(seconds=1)),  # the same reset, with jitter
            read(START - HOUR / 2, 82, START),  # another source, a little behind
            read(START + HOUR, 5, RESET),
        ],
        T0,
        8,
    )
    assert [(w.start, w.used_pct, w.current) for w in weeks] == [(START - WEEK, 83, False), (START, 5, True)]
    assert weeks[0].last_reading_at == START - HOUR / 2
    assert not any(w.may_be_higher for w in weeks)
    assert average_used(weeks) == 83  # the current week is not finished


def test_a_repeated_old_reading_does_not_fill_the_new_week() -> None:
    moved = START + 2 * DAY  # Claude reset the limit early
    weeks = week_use(
        [
            read(START + DAY, 60, RESET),
            read(moved + HOUR, 1, moved + WEEK),
            read(moved + 2 * HOUR, 60, RESET),  # an idle status line repeats what it knew
            read(moved + 3 * HOUR, 2, moved + WEEK),
        ],
        T0,
        8,
    )
    assert [(w.start, w.end, w.used_pct) for w in weeks][-1] == (moved, moved + WEEK, 2)
    assert (moved, moved + WEEK, 60) not in [(w.start, w.end, w.used_pct) for w in weeks]


def test_an_early_reset_ends_the_week_there() -> None:
    moved = START + 2 * DAY
    old, new = week_use([read(moved - HOUR, 60, RESET), read(moved + HOUR, 1, moved + WEEK)], T0, 8)
    assert (old.start, old.end, old.used_pct, old.current) == (START, moved, 60, False)
    assert (new.start, new.used_pct, new.current) == (moved, 1, True)


def test_a_week_nobody_watched_to_its_end_may_be_fuller() -> None:
    seen, unseen = (
        week_use([read(START - gap, 50, START)], T0, 8)[0].may_be_higher for gap in (5 * HOUR, 6 * HOUR)
    )
    assert (seen, unseen) == (False, True)


def test_only_the_last_weeks_and_no_invented_ones() -> None:
    readings = [read(RESET - i * WEEK - 3 * DAY, 10 * i, RESET - i * WEEK) for i in (5, 4, 2, 1, 0)]
    assert [w.used_pct for w in week_use(readings, T0, 5)] == [40, 20, 10, 0]  # week 3 has no reading
    assert [w.used_pct for w in week_use(readings, T0, 1)] == [0]
    assert week_use([], T0, 8) == []
    assert average_used([]) is None


def test_the_split_adds_up_to_the_reading() -> None:
    split = scaled_split(Split(manual=20, agent=10, invisible=10), 42)
    assert split == Split(manual=21, agent=10.5, invisible=10.5)
    assert scaled_split(None, 42) is None
    assert scaled_split(Split(0, 0, 0), 42) is None


def snapshot(ts: datetime, reset: datetime, code: float, chat: float, used: float) -> UsageSnapshot:
    return UsageSnapshot(
        ts=ts,
        subscription_type="max",
        readings=[
            LimitReading(ts=ts, bucket=SEVEN_DAY, used_pct=used, resets_at=reset, source=ReadingSource.PROBE)
        ],
        weekly_breakdown=[
            SurfaceShare(key="claude_code", display_name="Claude Code", pct_of_limit=code),
            SurfaceShare(key="chat", display_name="Chat", pct_of_limit=chat),
        ],
    )


def event(msg: str, ts: datetime, agent: bool, output: int) -> UsageEvent:
    return UsageEvent(
        message_id=msg,
        ts=ts,
        source=UsageSourceKind.AGENT if agent else UsageSourceKind.CC_LOG,
        session_id="s",
        model="claude-opus-5-5",
        tokens=TokenCounts(output=output),
        is_agent=agent,
    )


@pytest.fixture
def client(paths: Paths, clock: FakeClock) -> Iterator[TestClient]:
    app = create_app(paths, Settings(timezone="Europe/Amsterdam"), clock, background=False)
    with TestClient(app, base_url="http://127.0.0.1:8765") as c:
        token = load_or_create_token(paths.api_token_file)
        assert c.get(f"/auth?token={token}", follow_redirects=False).status_code == 303
        yield c


def test_api_requires_auth(paths: Paths, clock: FakeClock) -> None:
    app = create_app(paths, Settings(), clock, background=False)
    with TestClient(app, base_url="http://127.0.0.1:8765") as c:
        assert c.get("/api/insights/utilisation").status_code == 401


def test_api_without_readings(client: TestClient) -> None:
    assert client.get("/api/insights/utilisation").json() == {"weeks": [], "average_used_pct": None}


def test_api_reports_who_filled_each_week(client: TestClient, sm: sessionmaker[Session]) -> None:
    last = START - WEEK
    unsplit = LimitReading(
        ts=last - HOUR, bucket=SEVEN_DAY, used_pct=30, resets_at=last, source=ReadingSource.STATUSLINE
    )
    typed = unsplit.model_copy(
        update={
            "ts": START - 2 * HOUR,
            "used_pct": 99,
            "resets_at": None,
            "source": ReadingSource.MANUAL,
        }
    )
    with sm.begin() as s:
        insert_readings(s, [unsplit, typed])  # a typed-in percentage has no reset time and is not counted
        insert_events(
            s,
            [
                event("a", last + HOUR, agent=False, output=100),
                event("b", last + DAY, agent=True, output=200),
                event("c", START - HOUR, agent=True, output=100),
                event("d", START + HOUR, agent=False, output=900),
            ],
        )
        insert_snapshot(s, snapshot(START - 6 * HOUR, START, code=40, chat=10, used=50))
        # Zeros read before the reset must not replace the breakdown of the full week.
        insert_snapshot(s, snapshot(START - 5 * HOUR, START, code=0, chat=0, used=0))
        insert_snapshot(s, snapshot(START + 3 * HOUR, RESET, code=8, chat=2, used=10))

    body = client.get("/api/insights/utilisation").json()
    assert [w["used_pct"] for w in body["weeks"]] == [30, 50, 10]
    assert [w["current"] for w in body["weeks"]] == [False, False, True]
    assert body["average_used_pct"] == 40
    assert body["weeks"][0]["split"] is None
    assert body["weeks"][1]["split"] == pytest.approx({"manual": 10, "agent": 30, "invisible": 10})
    assert body["weeks"][2]["split"] == pytest.approx({"manual": 8, "agent": 0, "invisible": 2})
    assert body["weeks"][1]["start"] == "2026-11-13T09:00:00Z"
    assert len(client.get("/api/insights/utilisation?weeks=2").json()["weeks"]) == 2


@pytest.mark.parametrize("weeks", [0, 53])
def test_api_limits_the_range(client: TestClient, weeks: int) -> None:
    assert client.get(f"/api/insights/utilisation?weeks={weeks}").status_code == 422
