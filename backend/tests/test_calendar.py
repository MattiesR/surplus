"""The optional ICS calendar signal of the v2 forecast (ADR 0048): parsing, fetching, the feed, the feature,
the backtest's choice, the live forecast and the CLI."""

from __future__ import annotations

import random
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker
from structlog.testing import capture_logs
from typer.testing import CliRunner

from surplus import preferences
from surplus.api.app import create_app
from surplus.api.auth import load_or_create_token
from surplus.clock import FakeClock
from surplus.collector import calendar_feed
from surplus.collector.calendar_feed import CalendarFeed
from surplus.collector.contextual import CollectorContextual
from surplus.collector.service import Collector
from surplus.collector.sources import ics
from surplus.collector.sources.ics import CalendarError, fetch_ics, normalise_url, parse_busy
from surplus.config import Paths, Settings
from surplus.domain.events import EventBus
from surplus.domain.models import FIVE_HOUR
from surplus.predictor.backtest import V1, V2, V2_CALENDAR, BacktestReport, ModelScore, backtest
from surplus.predictor.baseline import SLOT, SlotObservation
from surplus.predictor.busy import UNKNOWN, BusyTimes
from surplus.predictor.contextual import BoostConfig, UsageSeries, fit_contextual, forecast_slots
from surplus.secrets import CALENDAR_URL, read_secret, write_secret

from conftest import T0

AMS = ZoneInfo("Europe/Amsterdam")
SECRET = "private-abc123"
URL = f"https://calendar.example/ical/{SECRET}/basic.ics"
START, END = datetime(2026, 10, 1, tzinfo=UTC), datetime(2026, 11, 30, tzinfo=UTC)
FAST = BoostConfig(n_trees=10, learning_rate=0.3)  # few trees: these tests fit many models


def ical(*events: str) -> bytes:
    """Each event is `;;`-separated property lines."""
    body = "".join(
        f"BEGIN:VEVENT\nUID:{i}\n" + e.replace(";;", "\n") + "\nEND:VEVENT\n" for i, e in enumerate(events)
    )
    return f"BEGIN:VCALENDAR\nVERSION:2.0\nPRODID:x\n{body}END:VCALENDAR\n".replace("\n", "\r\n").encode()


def spans(data: bytes) -> list[tuple[str, str]]:
    return [(f"{a:%m-%d %H:%M}", f"{b:%m-%d %H:%M}") for a, b in parse_busy(data, START, END, AMS).spans]


# ------------------------------------------------------------------------------------------ busy times


def test_busy_times_merge_clip_and_know_their_limits() -> None:
    h = timedelta(hours=1)
    busy = BusyTimes.build(
        [(T0 + h, T0 + 2 * h), (T0 - h, T0 + h / 2), (T0 + 1.5 * h, T0 + 3 * h), (T0 + 9 * h, T0 + 99 * h)],
        T0,
        T0 + 10 * h,
    )
    assert busy.spans == ((T0, T0 + h / 2), (T0 + h, T0 + 3 * h), (T0 + 9 * h, T0 + 10 * h))
    assert busy.share(T0) == 1 and busy.share(T0 + h / 2) == 0 and busy.share(T0 + 2.75 * h) == 1
    assert busy.share(T0 - SLOT) == UNKNOWN and busy.share(T0 + 10 * h) == UNKNOWN


def test_a_slot_can_be_partly_busy_and_time_before_the_first_event_is_unknown() -> None:
    m = timedelta(minutes=1)
    busy = BusyTimes.build(
        [(T0 + 3 * m, T0 + 6 * m), (T0 + 9 * m, T0 + 12 * m)], T0 - timedelta(days=1), T0 + SLOT
    )
    assert busy.share(T0) == pytest.approx(6 / 15)
    assert busy.share(T0 - timedelta(hours=3)) == UNKNOWN  # some calendars publish only the recent past


# --------------------------------------------------------------------------------------------- parsing


def test_recurring_events_follow_local_time_and_their_exceptions() -> None:
    weekly = (
        "DTSTART;TZID=Europe/Amsterdam:20200106T090000;;DTEND;TZID=Europe/Amsterdam:20200106T100000;;"
        "RRULE:FREQ=WEEKLY;UNTIL=20261103T000000Z;;EXDATE;TZID=Europe/Amsterdam:20261005T090000"
    )
    at = "RECURRENCE-ID;TZID=Europe/Amsterdam:"
    moved = f"{at}20261012T090000;;DTSTART:20261012T120000Z;;DTEND:20261012T130000Z"
    cancelled = f"{at}20261019T090000;;DTSTART:20261019T070000Z;;DTEND:20261019T080000Z;;STATUS:CANCELLED"
    data = ical(weekly, moved, cancelled).replace(b"UID:1", b"UID:0").replace(b"UID:2", b"UID:0")
    # 09:00 in Amsterdam is 07:00 UTC in summer, 08:00 in winter (from 25 October).
    assert spans(data) == [
        ("10-12 12:00", "10-12 13:00"),
        ("10-26 08:00", "10-26 09:00"),
        ("11-02 08:00", "11-02 09:00"),
    ]


def test_only_events_shown_as_busy_count() -> None:
    at = "DTSTART:20261102T100000Z;;DTEND:20261102T110000Z"
    assert spans(ical(at)) == [("11-02 10:00", "11-02 11:00")]
    for free in ("TRANSP:TRANSPARENT", "STATUS:CANCELLED", "X-MICROSOFT-CDO-BUSYSTATUS:FREE"):
        assert spans(ical(f"{at};;{free}")) == []


def test_all_day_floating_and_outlook_times() -> None:
    assert spans(ical("DTSTART;VALUE=DATE:20261102")) == [("11-01 23:00", "11-02 23:00")]
    assert spans(ical("DTSTART:20261102T100000;;DURATION:PT1H")) == [("11-02 09:00", "11-02 10:00")]
    outlook = "DTSTART;TZID=W. Europe Standard Time:20261102T100000;;DURATION:PT1H"
    assert spans(ical(outlook)) == [("11-02 09:00", "11-02 10:00")]


def test_one_bad_event_does_not_hide_the_rest() -> None:
    good = "DTSTART:20261102T100000Z;;DURATION:PT1H"
    minutely = "DTSTART:19700101T000000Z;;DURATION:PT1M;;RRULE:FREQ=MINUTELY"
    data = ical("SUMMARY:no start", "DTSTART:garbage", minutely, f"{good};;RRULE:FREQ=NOPE", good)
    assert spans(data) == [("11-02 10:00", "11-02 11:00")]


@pytest.mark.parametrize(
    "data", [b"", b"<html>Private title</html>", b"BEGIN:VEVENT\r\nEND:VEVENT\r\n", b"\xff\x00"]
)
def test_something_else_than_a_calendar_is_an_error_without_its_text(data: bytes) -> None:
    with pytest.raises(CalendarError) as exc:
        parse_busy(data, START, END, AMS)
    assert "Private" not in str(exc.value)


# -------------------------------------------------------------------------------------------- fetching


def test_urls_must_be_https_and_errors_never_repeat_them() -> None:
    assert normalise_url(f" webcal://h.example/{SECRET}?a=1#x ") == f"https://h.example/{SECRET}?a=1"
    for bad in (
        f"http://h.example/{SECRET}",
        f"file:///{SECRET}",
        SECRET,
        f"https:///{SECRET}",
        f"https://h:x/{SECRET}",
    ):
        with pytest.raises(ValueError, match=r".") as exc:
            normalise_url(bad)
        assert SECRET not in str(exc.value)


def _fetch(handler: object) -> bytes:
    return fetch_ics(URL, httpx.MockTransport(handler))  # type: ignore[arg-type]


def test_fetch_reads_with_get_and_follows_only_encrypted_redirects() -> None:
    seen: list[str] = []

    def moved(request: httpx.Request) -> httpx.Response:
        seen.append(request.method)
        if request.url.host == "calendar.example":
            return httpx.Response(302, headers={"Location": "https://cdn.example/x"})
        return httpx.Response(200, content=b"ok")

    assert _fetch(moved) == b"ok" and seen == ["GET", "GET"]
    with pytest.raises(CalendarError, match="unencrypted"):
        _fetch(lambda r: httpx.Response(302, headers={"Location": f"http://calendar.example/{SECRET}"}))


def test_fetch_errors_and_limits_never_name_the_url(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"cannot reach {request.url}")

    for handler, why in ((broken, "ConnectError"), (lambda r: httpx.Response(404), "HTTP 404")):
        with pytest.raises(CalendarError, match=why) as exc:
            _fetch(handler)
        assert SECRET not in str(exc.value)
    monkeypatch.setattr(ics, "MAX_BYTES", 10)
    with pytest.raises(CalendarError, match="larger"):
        _fetch(lambda r: httpx.Response(200, content=b"x" * 11))
    monkeypatch.setattr(ics, "TOTAL_TIMEOUT_S", -1.0)
    with pytest.raises(CalendarError, match="longer"):
        _fetch(lambda r: httpx.Response(200, content=b"x"))


# -------------------------------------------------------------------------------------------- the feed


class Server:
    """A calendar server with one meeting tomorrow, that can fail."""

    def __init__(self) -> None:
        self.fetched: list[str] = []
        self.fails = False

    def __call__(self, url: str) -> bytes:
        self.fetched.append(url)
        if self.fails:
            raise CalendarError("the calendar server answered HTTP 500")
        return ical(f"DTSTART:{T0 + timedelta(days=1):%Y%m%dT%H%M%SZ};;DURATION:PT1H;;SUMMARY:Private title")


def test_feed_is_off_without_a_url_and_forgets_a_removed_one(clock: FakeClock) -> None:
    url: list[str | None] = [None]
    server = Server()
    feed = CalendarFeed(clock, lambda: url[0], UTC, server)
    feed.tick()
    assert server.fetched == [] and feed.current() is None
    url[0] = URL
    with capture_logs() as logs:
        feed.tick()
    current = feed.current()
    assert current is not None and len(current[1].spans) == 1
    for text in (str(logs), str(feed.state)):
        assert SECRET not in text and "Private" not in text
    url[0] = None
    feed.tick()
    assert feed.current() is None and feed.state.read_at is None


def test_feed_refreshes_hourly_retries_sooner_and_goes_stale(clock: FakeClock) -> None:
    url = [URL]
    server = Server()
    feed = CalendarFeed(clock, lambda: url[0], UTC, server)
    feed.tick()
    clock.advance(timedelta(minutes=59))
    feed.tick()
    assert len(server.fetched) == 1
    server.fails = True
    clock.advance(timedelta(minutes=1))
    feed.tick()
    assert len(server.fetched) == 2 and "HTTP 500" in (feed.state.error or "")
    assert feed.current() is not None  # what was read before still holds
    clock.advance(timedelta(minutes=15))
    feed.tick()
    assert len(server.fetched) == 3
    clock.advance(timedelta(hours=23))
    assert feed.current() is None  # a day old: v2 does without it
    url[0] = URL + "2"  # another calendar is read at once
    server.fails = False
    feed.tick()
    assert len(server.fetched) == 4 and feed.current() is not None


async def test_the_feed_loop_survives_errors(clock: FakeClock, monkeypatch: pytest.MonkeyPatch) -> None:
    class StopError(BaseException):
        pass

    sleeps: list[float] = []

    async def sleep(seconds: float) -> None:
        sleeps.append(seconds)
        if len(sleeps) == 2:
            raise StopError

    def broken() -> str:
        raise OSError("disk")

    monkeypatch.setattr(calendar_feed.asyncio, "sleep", sleep)
    with pytest.raises(StopError):
        await CalendarFeed(clock, broken, UTC).run_forever()
    assert len(sleeps) == 2


# ---------------------------------------------------------------------- the feature and the backtest


def _meetings(weeks: int = 9, seed: int = 5) -> tuple[list[SlotObservation], BusyTimes]:
    """The user works 9-18, except during a 3-hour meeting on random days: only the calendar knows which."""
    rng = random.Random(seed)
    start = datetime.combine(date(2026, 11, 25) - timedelta(weeks=weeks), datetime.min.time(), tzinfo=UTC)
    meetings = [
        (day + timedelta(hours=h), day + timedelta(hours=h + 3))
        for day in (start + timedelta(days=i) for i in range(weeks * 7 + 3))
        for h in (9, 12, 15)
        if rng.random() < 0.5
    ]
    busy = BusyTimes.build(meetings, start, T0 + timedelta(days=2))
    obs: list[SlotObservation] = []
    t = start
    while t < T0 + timedelta(days=2):
        obs.append(SlotObservation(t, 1.0 if 9 <= t.hour < 18 and busy.share(t) <= 0 else 0.0))
        t += SLOT
    return obs, busy


def _past(obs: list[SlotObservation], now: datetime) -> list[SlotObservation]:
    return [o for o in obs if o.slot_start + SLOT <= now]


def test_backtest_scores_the_calendar_next_to_plain_v2() -> None:
    obs, busy = _meetings()
    obs = _past(obs, T0)
    plain = backtest(FIVE_HOUR, obs, T0, boost=FAST)
    both = backtest(FIVE_HOUR, obs, T0, boost=FAST, busy=busy)
    assert [s.model for s in plain.scores] == [V1, V2]
    assert both.scores[:2] == plain.scores  # the calendar changes nothing in the other scores
    v2, cal = both.score(V2), both.score(V2_CALENDAR)
    assert v2 and cal and v2.score and cal.score and cal.points == v2.points
    assert cal.score < 0.7 * v2.score
    assert both.v2_variant() == V2_CALENDAR and both.v2_variant(calendar=False) == V2


def test_the_calendar_is_used_only_when_it_scores_better() -> None:
    def report(cal: float) -> BacktestReport:
        scores = tuple(
            ModelScore(m, s / 2, s / 2, 700, 4) for m, s in ((V1, 1.0), (V2, 0.8), (V2_CALENDAR, cal))
        )
        return BacktestReport(FIVE_HOUR, T0, T0 - timedelta(weeks=4), 4, scores)

    assert report(0.7).v2_variant() == V2_CALENDAR
    assert report(0.8).v2_variant() == V2 and report(0.9).v2_variant() == V2
    assert report(0.9).v2_better  # plain v2 still counts


def test_a_model_and_its_series_must_agree_on_the_calendar() -> None:
    obs, busy = _meetings(weeks=2)
    series = UsageSeries.build(_past(obs, T0), T0)
    model = fit_contextual(FIVE_HOUR, series, T0, FAST)
    with pytest.raises(ValueError, match="calendar"):
        forecast_slots(
            model, UsageSeries(series.start, series.values, series.observed, UTC, busy), T0, T0 + SLOT
        )


# ------------------------------------------------------------------------------------- live forecast


class FixedFeed(CalendarFeed):
    """A feed whose calendar the test sets."""

    def __init__(self, clock: FakeClock, value: tuple[str, BusyTimes] | None) -> None:
        super().__init__(clock, lambda: None, UTC)
        self.value = value

    def current(self) -> tuple[str, BusyTimes] | None:
        return self.value


def test_the_live_forecast_uses_the_calendar_the_backtest_scored(
    sm: sessionmaker[Session], paths: Paths, clock: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    obs, busy = _meetings()
    feed = FixedFeed(clock, None)
    c = Collector(sm, paths, Settings(), clock, EventBus(), calendar=feed)
    c.backtest_boost = FAST
    monkeypatch.setattr(c, "user_observations", lambda bucket: _past(obs, clock.now()))
    v2 = CollectorContextual(c)
    c.run_backtests()
    plain = v2.backtest(FIVE_HOUR)
    assert plain is not None and not c.backtest_due()

    feed.value = ("one", busy)  # turned on: used only after a backtest, which is due at once
    assert v2.backtest(FIVE_HOUR) == plain and c.backtest_due()
    c.run_backtests()
    assert not c.backtest_due()
    scored = v2.backtest(FIVE_HOUR)
    assert scored is not None and scored.v2_loss < plain.v2_loss

    meeting_start = next(a for a, _ in busy.spans if a > T0)
    clock.set(meeting_start - timedelta(hours=1) if meeting_start.hour > 9 else meeting_start)
    end = clock.now() + timedelta(hours=5)
    slots = v2.forecast(FIVE_HOUR, clock.now(), end)
    assert slots is not None and len(slots) == 20
    free = [s.p90_pct for s in slots if busy.share(s.slot_start) == 0 and 9 <= s.slot_start.hour < 18]
    meeting = [s.p90_pct for s in slots if busy.share(s.slot_start) == 1]
    assert free and meeting and min(free) > max(meeting)

    feed.value = None  # gone since the last verdict: no forecast rather than one the gate did not judge
    assert v2.forecast(FIVE_HOUR, clock.now(), end) is None
    assert v2.backtest(FIVE_HOUR) == plain  # then the verdict is about plain v2 again
    assert v2.forecast(FIVE_HOUR, clock.now(), end) is not None

    feed.value = ("another", busy)  # the stored score is about the first calendar
    assert c.scored_calendar() is None and v2.backtest(FIVE_HOUR) == plain and c.backtest_due()
    with sm() as s:
        assert preferences.calendar_scored(s) == "one"


# --------------------------------------------------------------------------------------- app and CLI


def test_api_reports_the_calendar_without_its_url(
    paths: Paths, clock: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = create_app(paths, Settings(), clock, background=False)
    headers = {"Authorization": f"Bearer {load_or_create_token(paths.api_token_file)}"}
    feed: CalendarFeed = app.state.collector.calendar
    server = Server()
    monkeypatch.setattr(feed, "fetch", server)
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:

        def calendar() -> dict[str, object]:
            resp = client.get("/api/forecast/backtest", headers=headers)
            assert SECRET not in resp.text
            return dict(resp.json()["calendar"])

        assert calendar() == {"configured": False, "usable": False, "read_at": None, "error": None}
        write_secret(paths.secrets_file, CALENDAR_URL, URL)
        feed.tick()
        assert server.fetched == [URL]
        assert calendar()["usable"] is True and calendar()["error"] is None
        server.fails = True
        clock.advance(timedelta(hours=25))
        feed.tick()
        assert calendar()["usable"] is False and "HTTP 500" in str(calendar()["error"])


def test_cli_never_echoes_the_link(paths: Paths, monkeypatch: pytest.MonkeyPatch) -> None:
    from surplus.cli import app

    monkeypatch.setenv("SURPLUS_CONFIG_DIR", str(paths.config_dir))
    monkeypatch.setenv("SURPLUS_DATA_DIR", str(paths.data_dir))
    runner = CliRunner()

    def run(*args: str, code: int = 0) -> str:
        result = runner.invoke(app, ["calendar", *args])
        assert result.exit_code == code, result.output
        assert SECRET not in result.output
        return result.output

    assert "calendar: off" in run("status")
    run("test", code=1)
    monkeypatch.setattr("getpass.getpass", lambda prompt: f"http://calendar.example/{SECRET}")
    run("url", code=2)
    assert read_secret(paths.secrets_file, CALENDAR_URL) is None
    monkeypatch.setattr("getpass.getpass", lambda prompt: URL.replace("https", "webcal"))
    run("url")
    assert read_secret(paths.secrets_file, CALENDAR_URL) == URL and "calendar: on" in run("status")

    tomorrow = datetime.now(UTC) + timedelta(days=1)
    event = ical(f"DTSTART:{tomorrow:%Y%m%dT%H%M%SZ};;DURATION:PT90M;;SUMMARY:Private title")
    monkeypatch.setattr(ics, "fetch_ics", lambda url: event)
    out = run("test")
    assert "1.5 of the next 168 hours" in out and "Private" not in out
    run("off")
    assert read_secret(paths.secrets_file, CALENDAR_URL) is None and "No calendar" in run("off")
