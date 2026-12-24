"""Days off and calendar busy times for the v2 forecast (ADR 0049, T-033)."""

from __future__ import annotations

import json
import random
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import httpx
import numpy as np
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker
from structlog.testing import capture_logs
from typer.testing import CliRunner

from surplus import preferences
from surplus.api.app import create_app
from surplus.api.auth import load_or_create_token
from surplus.cli import app as cli
from surplus.clock import FakeClock
from surplus.collector.contextual import CollectorContextual
from surplus.collector.service import Collector
from surplus.collector.sources import calendar as source
from surplus.config import Paths, Settings
from surplus.db.models import SettingRow
from surplus.domain.events import EventBus
from surplus.domain.models import FIVE_HOUR
from surplus.predictor.backtest import V1, V2, V2_CALENDAR, backtest
from surplus.predictor.baseline import SLOT, SlotObservation
from surplus.predictor.busy import BusyTimes
from surplus.predictor.context import (
    BusySpan,
    Calendar,
    DayRange,
    ForecastContext,
    busy_slots,
    day_ranges,
    days_in,
    merge_spans,
    without,
)
from surplus.predictor.contextual import BoostConfig, UsageSeries, fit_contextual, forecast_slots
from surplus.secrets import CALENDAR_URL, ICS_URL, read_secret, write_secret

from conftest import T0

FAST = BoostConfig(n_trees=20)
BERLIN = ZoneInfo("Europe/Berlin")
LINK = "https://calendar.example.com/private-s3cret/basic.ics"
START, END = datetime(2026, 11, 1, tzinfo=UTC), datetime(2026, 11, 30, tzinfo=UTC)
HOUR = timedelta(hours=1)


def _observe(usage: Callable[[datetime], float], weeks: int = 6, end: datetime = T0) -> list[SlotObservation]:
    n = weeks * 7 * 96
    return [SlotObservation(t, usage(t)) for t in (end - (n - i) * SLOT for i in range(n))]


def _p90(obs: list[SlotObservation], context: ForecastContext, origin: datetime) -> list[float]:
    series = UsageSeries.build(obs, T0, UTC, context)
    model = fit_contextual(FIVE_HOUR, series, T0, FAST)
    return [f.p90_pct for f in forecast_slots(model, series, origin, origin + 5 * HOUR)]


# ------------------------------------------------------------------------------------------- pure


def test_day_ranges() -> None:
    days = days_in(date(2026, 12, 24), date(2026, 12, 26)) | days_in(date(2026, 12, 27), date(2026, 12, 27))
    assert day_ranges(days) == (DayRange(date(2026, 12, 24), date(2026, 12, 27)),)
    assert day_ranges(without(days, date(2026, 12, 25), date(2026, 12, 25))) == (
        DayRange(date(2026, 12, 24), date(2026, 12, 24)),
        DayRange(date(2026, 12, 26), date(2026, 12, 27)),
    )
    with pytest.raises(ValueError, match="on or after"):
        days_in(date(2026, 12, 2), date(2026, 12, 1))
    with pytest.raises(ValueError, match="at most 92 days"):
        days_in(date(2026, 1, 1), date(2027, 1, 1))


def test_busy_slots_and_merging() -> None:
    a = BusySpan(START + timedelta(minutes=5), START + timedelta(minutes=20))
    b = BusySpan(START + timedelta(minutes=15), START + timedelta(minutes=30))
    assert merge_spans([b, a], START, END) == (BusySpan(a.start, b.end),)
    assert busy_slots([a, b]) == {START, START + SLOT}
    assert merge_spans([BusySpan(START - 2 * HOUR, START - HOUR)], START, END) == ()


# ------------------------------------------------------------------------------------------ model


def test_v2_learns_what_a_day_off_does() -> None:
    rng = random.Random(1)
    off = frozenset(d for i in range(1, 43) if rng.random() < 0.3 for d in [(T0 - timedelta(days=i)).date()])
    obs = _observe(lambda t: 1.0 if 9 <= t.hour < 18 and t.date() not in off else 0.0)
    morning = datetime(T0.year, T0.month, T0.day, 9, tzinfo=UTC) + timedelta(days=1)
    tomorrow = morning.date()
    assert max(_p90(obs, ForecastContext(off | {tomorrow}), morning)) < 0.5
    assert min(_p90(obs, ForecastContext(off), morning)) > 0.5
    # Without a past day off there is nothing to learn: marking tomorrow changes nothing.
    assert _p90(obs, ForecastContext(frozenset({tomorrow})), morning) == _p90(obs, ForecastContext(), morning)

    known = backtest(FIVE_HOUR, obs, T0, weeks=2, boost=FAST, context=ForecastContext(off))
    blind = backtest(FIVE_HOUR, obs, T0, weeks=2, boost=FAST)
    k, b = known.score(V2), blind.score(V2)
    assert k is not None and b is not None and k.score is not None and b.score is not None
    assert k.score < b.score
    assert known.score(V1) == blind.score(V1)  # v1 does not know about days off


@pytest.mark.parametrize("hourly", [False, True])
@pytest.mark.parametrize("busy_usage", [0.0, 3.0])
def test_a_calendar_only_raises_the_p90(busy_usage: float, hourly: bool) -> None:
    """Whether meetings go with less or with more usage: no slot, busy or free, falls below the forecast made
    without the calendar (owner decision T-033 Q3), and the P50 stays the same. With `hourly`, both models also
    have the hourly calendar (ADR 0048), here one with other meetings."""
    rng = random.Random(2)
    busy = frozenset(
        t + i * SLOT
        for d in range(-43, 2)
        for h in range(9, 18)
        if rng.random() < 0.3
        for t in [datetime(T0.year, T0.month, T0.day, h, tzinfo=UTC) + timedelta(days=d)]
        for i in range(4)
    )

    def usage(t: datetime) -> float:
        return (busy_usage if t in busy else 1.0) if 9 <= t.hour < 18 else 0.0

    obs = _observe(usage)
    raised = 0
    with_cal = UsageSeries.build(obs, T0, UTC, ForecastContext(busy=busy))
    without_cal = UsageSeries.build(obs, T0, UTC)
    if hourly:
        lunches = [(T0 + timedelta(days=d), T0 + timedelta(days=d) + HOUR) for d in range(-42, 2, 3)]
        other = BusyTimes.build(lunches, T0 - timedelta(weeks=6), T0 + timedelta(days=2))
        with_cal, without_cal = replace(with_cal, busy=other), replace(without_cal, busy=other)
    m1 = fit_contextual(FIVE_HOUR, with_cal, T0, FAST)
    m0 = fit_contextual(FIVE_HOUR, without_cal, T0, FAST)
    assert m1.p90_calendar is not None and m0.p90_calendar is None
    for h in range(0, 24, 3):
        origin = T0 - timedelta(days=2) + h * HOUR
        a = forecast_slots(m1, with_cal, origin, origin + 5 * HOUR)
        b = forecast_slots(m0, without_cal, origin, origin + 5 * HOUR)
        for x, y in zip(a, b, strict=True):
            assert x.p90_pct >= y.p90_pct and x.p50_pct == y.p50_pct
            raised += x.p90_pct > y.p90_pct + 0.1
    assert (raised > 0) == (busy_usage > 1.0)


def test_both_backtest_variants_know_the_days_off() -> None:
    """The hourly calendar's variant (ADR 0048) is v2 plus that calendar, so it keeps the other inputs."""
    off = frozenset((T0 - timedelta(days=i)).date() for i in range(1, 43) if i % 5 in (0, 2))
    obs = _observe(lambda t: 1.0 if 9 <= t.hour < 18 and t.date() not in off else 0.0)
    nothing = BusyTimes.build([], T0 - timedelta(weeks=8), T0 + timedelta(days=1))  # adds no information
    report = backtest(FIVE_HOUR, obs, T0, weeks=2, boost=FAST, busy=nothing, context=ForecastContext(off))
    plain, calendar = report.score(V2), report.score(V2_CALENDAR)
    assert plain is not None and calendar is not None and plain.score == calendar.score
    assert report.v2_variant() == V2  # no better, so not used


def test_a_calendar_without_past_events_changes_nothing() -> None:
    obs = _observe(lambda t: 1.0 if 9 <= t.hour < 18 else 0.0, weeks=3)
    ahead = ForecastContext(busy=frozenset(T0 + i * SLOT for i in range(20)))
    assert np.allclose(_p90(obs, ahead, T0), _p90(obs, ForecastContext(), T0))


# ------------------------------------------------------------------------------------------ store


def test_preferences_round_trip(sm: sessionmaker[Session]) -> None:
    days = days_in(date(2026, 12, 24), date(2026, 12, 31)) | {date(2026, 11, 2)}
    cal = Calendar(T0, START, END, (BusySpan(START + HOUR, START + 2 * HOUR),))
    with sm.begin() as s:
        assert preferences.get_days_off(s) == frozenset() and preferences.get_calendar(s) is None
        preferences.set_days_off(s, days)
        preferences.set_calendar(s, cal)
    with sm.begin() as s:
        assert preferences.get_days_off(s) == days and preferences.get_calendar(s) == cal
        assert preferences.clear_calendar(s) and not preferences.clear_calendar(s)
        s.merge(SettingRow(key=preferences.DAYS_OFF_KEY, value_json='["x"]'))
        s.merge(SettingRow(key=preferences.CALENDAR_KEY, value_json='{"fetched_at": 1}'))
        s.flush()
        assert preferences.get_days_off(s) == frozenset() and preferences.get_calendar(s) is None


def test_the_live_model_refits_when_the_days_change(
    sm: sessionmaker[Session], paths: Paths, clock: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    c = Collector(sm, paths, Settings(), clock, EventBus())
    c.backtest_boost = FAST
    obs = _observe(lambda t: 1.0 if 9 <= t.hour < 18 else 0.0, weeks=2)
    monkeypatch.setattr(c, "user_observations", lambda bucket: obs)
    v2 = CollectorContextual(c)

    def fits() -> int:
        with capture_logs() as logs:
            v2.forecast(FIVE_HOUR, clock.now(), clock.now() + 5 * HOUR)
        return sum(e["event"] == "forecast.v2_fitted" for e in logs)

    assert (fits(), fits()) == (1, 0)
    with sm.begin() as s:
        preferences.set_days_off(s, {T0.date()})
    assert (fits(), fits()) == (1, 0)
    with sm.begin() as s:
        preferences.set_calendar(s, Calendar(T0, START, END, (BusySpan(START, START + HOUR),)))
    assert (fits(), fits()) == (1, 0)


# -------------------------------------------------------------------------------------------- ICS


def _event(*lines: str, uid: str = "") -> str:
    head = f"BEGIN:VEVENT\r\nUID:{uid or abs(hash(lines))}\r\nDTSTAMP:20260101T000000Z\r\nSUMMARY:Dentist"
    return "\r\n".join((head, *lines, "END:VEVENT\r\n"))


def _ics(*events: str) -> bytes:
    return f"BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:t\r\n{''.join(events)}END:VCALENDAR\r\n".encode()


def _starts(*events: str) -> list[str]:
    return [f"{s.start:%d %H:%M}" for s in source.busy_spans(_ics(*events), START, END, BERLIN)]


GOOD = _event("DTSTART:20261103T090000Z", "DTEND:20261103T100000Z", uid="good")


def test_ics_series_with_outlook_zones_exceptions_and_moved_dates() -> None:
    zone = "TZID=W. Europe Standard Time"
    series = _event(
        f"DTSTART;{zone}:20261002T090000",
        f"DTEND;{zone}:20261002T100000",
        "RRULE:FREQ=WEEKLY;BYDAY=FR",
        f"EXDATE;{zone}:20261113T090000",
        uid="a",
    )
    moved = _event(
        f"RECURRENCE-ID;{zone}:20261120T090000",
        f"DTSTART;{zone}:20261120T150000",
        f"DTEND;{zone}:20261120T160000",
        uid="a",
    )
    gone = _event(
        f"RECURRENCE-ID;{zone}:20261127T090000",
        f"DTSTART;{zone}:20261127T090000",
        f"DTEND;{zone}:20261127T100000",
        "STATUS:CANCELLED",
        uid="a",
    )
    assert _starts(series, moved, gone) == ["06 08:00", "20 14:00"]


def test_ics_floating_times_are_local() -> None:
    assert _starts(_event("DTSTART:20261102T090000", "DURATION:PT30M")) == ["02 08:00"]


@pytest.mark.parametrize(
    "lines",
    [
        ("DTSTART;VALUE=DATE:20261102", "DTEND;VALUE=DATE:20261103"),
        ("DTSTART:20261102T090000Z", "DTEND:20261102T100000Z", "TRANSP:TRANSPARENT"),
        ("DTSTART:20261102T090000Z", "DTEND:20261102T100000Z", "STATUS:CANCELLED"),
        ("DTSTART:20261102T090000Z", "DTEND:20261102T100000Z", "RRULE:FREQ=SECONDLY"),
        ("DTSTART:20261102T090000Z", "DTEND:20261102T100000Z", "RRULE:FREQ=DAILY;BYMINUTE=1,2,3"),
        ("DTSTART:20261102T090000Z", "DTEND:20261102T100000Z", "RRULE:FREQ=DAILY;INTERVAL=0"),
        ("DTSTART:20261102T090000Z", "DTEND:20261102T100000Z", "RRULE:FREQ=NONSENSE"),
        ("DTSTART:garbage", "DTEND:20261102T100000Z"),
        ("DTEND:20261102T100000Z",),
    ],
)
def test_ics_events_that_are_not_busy_or_not_readable_are_skipped(lines: tuple[str, ...]) -> None:
    assert _starts(_event(*lines), GOOD) == ["03 09:00"]


def test_ics_that_is_no_calendar() -> None:
    for body in (b"", b"<html>Sign in</html>", GOOD.encode()):
        with pytest.raises(source.CalendarError, match="does not return a calendar"):
            source.busy_spans(body, START, END, UTC)


# --------------------------------------------------------------------------------------- download


def _client(handler: Callable[[httpx.Request], httpx.Response]) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_calendar_links() -> None:
    assert source.parse_url(" webcal://example.com/a.ics ") == "https://example.com/a.ics"
    for bad in (
        "http://example.com/s3cret.ics",
        "s3cret",
        "https:///s3cret",
        "file:///s3cret",
        "https://[s3cret",
    ):
        with pytest.raises(ValueError) as err:  # noqa: PT011 - the text is what is checked
            source.parse_url(bad)
        assert "s3cret" not in str(err.value)


def test_download_follows_https_redirects_only() -> None:
    def moved(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/new.ics":
            return httpx.Response(200, content=b"ok")
        return httpx.Response(302, headers={"location": "/new.ics"})

    assert source.download(LINK, _client(moved)) == b"ok"
    plain = _client(lambda r: httpx.Response(302, headers={"location": "http://example.com/s3cret"}))
    with pytest.raises(source.CalendarError, match="https") as err:
        source.download(LINK, plain)
    assert "s3cret" not in str(err.value)
    loop = _client(lambda r: httpx.Response(302, headers={"location": LINK}))
    with pytest.raises(source.CalendarError, match="redirects too often"):
        source.download(LINK, loop)


def test_download_errors_never_carry_the_link(monkeypatch: pytest.MonkeyPatch) -> None:
    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"cannot reach {request.url}")

    monkeypatch.setattr(source, "MAX_BYTES", 3_000_000)
    for handler, text in (
        (down, "ConnectError"),
        (lambda r: httpx.Response(404), "HTTP 404"),
        (lambda r: httpx.Response(200, content=b"x" * 3_000_001), "larger than 3 MB"),
    ):
        with pytest.raises(source.CalendarError, match=text) as err:
            source.download(LINK, _client(handler))
        assert "s3cret" not in str(err.value) and err.value.__cause__ is None


# ------------------------------------------------------------------------------------ API and CLI


def test_api(paths: Paths, monkeypatch: pytest.MonkeyPatch) -> None:
    clock = FakeClock(datetime(2026, 11, 2, 12, tzinfo=UTC))
    app = create_app(paths, Settings(timezone="UTC"), clock, background=False)
    with TestClient(app, base_url="http://127.0.0.1:8765") as c:
        h = {"Authorization": f"Bearer {load_or_create_token(paths.api_token_file)}"}
        assert c.get("/api/forecast/context").status_code == 401
        r = c.get("/api/forecast/context", headers=h).json()
        assert r["days_off"] == [] and r["calendar"] == {
            "configured": False,
            "fetched_at": None,
            "covers_until": None,
            "busy_hours_next_week": None,
        }
        url = "/api/forecast/days-off"
        r = c.post(url, json={"first_day": "2026-12-24", "last_day": "2026-12-26"}, headers=h).json()
        assert r["days_off"] == [{"first_day": "2026-12-24", "last_day": "2026-12-26"}]
        bad = c.post(url, json={"first_day": "2026-12-24", "last_day": "2026-12-01"}, headers=h)
        assert bad.status_code == 422
        r = c.delete(url, params={"first_day": "2026-12-25", "last_day": "2027-12-31"}, headers=h).json()
        assert r["days_off"] == [{"first_day": "2026-12-24", "last_day": "2026-12-24"}]

        assert c.post("/api/forecast/calendar/refresh", headers=h).status_code == 409
        write_secret(paths.secrets_file, ICS_URL, LINK)
        monkeypatch.setattr(source.fetch, "__defaults__", (lambda url: _ics(GOOD),))
        with capture_logs() as logs:
            ok = c.post("/api/forecast/calendar/refresh", headers=h)
        assert ok.status_code == 200
        cal = ok.json()["calendar"]
        assert cal["configured"] and cal["busy_hours_next_week"] == 1.0
        assert "s3cret" not in ok.text + json.dumps(logs, default=str)

        def broken(url: str) -> bytes:
            raise source.CalendarError("the calendar server answered HTTP 500")

        monkeypatch.setattr(source.fetch, "__defaults__", (broken,))
        failed = c.post("/api/forecast/calendar/refresh", headers=h)
        assert failed.status_code == 502 and "HTTP 500" in failed.text
        # The last busy times stay; nothing but times is stored.
        assert c.get("/api/forecast/context", headers=h).json()["calendar"] == cal
        with app.state.collector.sm() as s:
            rows = "".join(s.scalars(select(SettingRow.value_json)))
        assert "Dentist" not in rows and "s3cret" not in rows


def test_cli(paths: Paths, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Paths, "from_env", classmethod(lambda cls: paths))
    monkeypatch.setattr("getpass.getpass", lambda prompt="": LINK)
    run = CliRunner()
    assert "none" in run.invoke(cli, ["days-off"]).output
    assert "2026-12-24 to 2026-12-26" in run.invoke(cli, ["days-off", "2026-12-24", "2026-12-26"]).output
    assert "2026-12-24 to 2026-12-25." in run.invoke(cli, ["days-off", "2026-12-26", "--remove"]).output
    assert run.invoke(cli, ["days-off", "tomorrow"]).exit_code != 0

    assert run.invoke(cli, ["calendar", "refresh"]).exit_code == 1
    saved = run.invoke(cli, ["calendar", "url", "--on-demand"])
    assert saved.exit_code == 0 and "s3cret" not in saved.output
    assert read_secret(paths.secrets_file, ICS_URL) == LINK
    assert read_secret(paths.secrets_file, CALENDAR_URL) is None  # never read every hour
    monkeypatch.setattr(source.fetch, "__defaults__", (lambda url: _ics(),))
    assert "0 busy times" in run.invoke(cli, ["calendar", "refresh"]).output
    assert "link stored, last fetched" in run.invoke(cli, ["calendar", "status"]).output
    assert "calendar: off" in run.invoke(cli, ["calendar", "status"]).output
    assert run.invoke(cli, ["calendar", "url"]).exit_code == 0
    assert read_secret(paths.secrets_file, CALENDAR_URL) == LINK
    assert "Calendar off" in run.invoke(cli, ["calendar", "off"]).output  # both links, and the busy times
    assert read_secret(paths.secrets_file, ICS_URL) is None
    assert read_secret(paths.secrets_file, CALENDAR_URL) is None
    assert "no link" in run.invoke(cli, ["calendar", "status"]).output
