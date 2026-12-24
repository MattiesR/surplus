"""Read an ICS calendar (a private link from Google, Outlook, Nextcloud, …) as busy times (ADR 0048).

- **Read-only.** One HTTPS GET, nothing is ever sent to the calendar.
- **The URL is a secret:** anyone who has it can read the calendar. It is never logged, and errors never
  repeat it or any of the calendar's text.
- **Only times leave this module.** Titles, places and people are dropped while parsing.

Busy = what calendar apps show as busy: not marked free (`TRANSP:TRANSPARENT`, or Outlook's own field), and
not cancelled. That includes all-day events marked as busy. Recurring events, moved or cancelled occurrences
and time zones are handled by the `icalendar` and `recurring-ical-events` libraries.
"""

from __future__ import annotations

import logging
import time
from datetime import UTC, date, datetime, tzinfo
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import httpx
import recurring_ical_events
from icalendar import Calendar

from surplus.predictor.busy import BusyTimes, Span

logging.getLogger("httpx").setLevel(logging.WARNING)  # its INFO lines print the URL

MAX_BYTES = 10 * 1024 * 1024
MAX_REDIRECTS = 5
READ_TIMEOUT_S = 10.0
TOTAL_TIMEOUT_S = 30.0  # a server that keeps dripping bytes never trips the read timeout
# No meeting repeats this often, and expanding such a rule over eight weeks is expensive.
SUB_DAILY = frozenset({"SECONDLY", "MINUTELY", "HOURLY"})


class CalendarError(Exception):
    """The calendar could not be read. The text never contains the URL or anything from the calendar."""


def normalise_url(url: str) -> str:
    """The https:// form of a calendar link (`webcal://` is the same link). Errors never repeat the URL."""
    try:
        parts = urlsplit(url.strip())
        host = parts.hostname
        _ = parts.port  # raises on a bad port
    except ValueError:
        raise ValueError("not a URL") from None
    if parts.scheme not in ("https", "webcal"):
        raise ValueError("use an https:// (or webcal://) link, so the calendar is encrypted on its way here")
    if not host:
        raise ValueError("the URL has no host")
    return urlunsplit(("https", parts.netloc, parts.path, parts.query, ""))


def _require_https(request: httpx.Request) -> None:
    if request.url.scheme != "https":
        raise CalendarError("the calendar server redirects to an unencrypted address")


def fetch_ics(url: str, transport: httpx.BaseTransport | None = None) -> bytes:
    """The calendar file behind `url`, within the size and time limits. Blocking."""
    started = time.monotonic()
    try:
        with (
            httpx.Client(
                timeout=READ_TIMEOUT_S,
                follow_redirects=True,
                max_redirects=MAX_REDIRECTS,
                event_hooks={"request": [_require_https]},
                transport=transport,
            ) as client,
            client.stream("GET", normalise_url(url)) as resp,
        ):
            if not resp.is_success:
                raise CalendarError(f"the calendar server answered HTTP {resp.status_code}")
            body = bytearray()
            for chunk in resp.iter_bytes():
                body += chunk
                if len(body) > MAX_BYTES:
                    raise CalendarError(f"the calendar is larger than {MAX_BYTES // 1024 // 1024} MB")
                if time.monotonic() - started > TOTAL_TIMEOUT_S:
                    raise CalendarError(f"the calendar took longer than {TOTAL_TIMEOUT_S:.0f} s to load")
            return bytes(body)
    except (CalendarError, ValueError) as exc:
        raise CalendarError(str(exc)) from None
    except Exception as exc:  # any error text may carry the URL: keep only its type
        raise CalendarError(f"the calendar could not be loaded ({type(exc).__name__})") from None


def parse_busy(data: bytes, start: datetime, end: datetime, tz: tzinfo) -> BusyTimes:
    """The busy times of a calendar within [start, end). `tz`: for all-day and zoneless times."""
    try:
        calendars = Calendar.from_ical(data, multiple=True)
        spans: list[Span] = []
        for cal in calendars:
            if cal.name != "VCALENDAR":
                raise CalendarError("the link does not lead to an ICS calendar")
            cal.subcomponents = [c for c in cal.subcomponents if c.name != "VEVENT" or _usable(c)]
            occurrences = recurring_ical_events.of(cal, skip_bad_series=True).between(start, end)
            spans += [(_utc(e.start, tz), _utc(e.end, tz)) for e in occurrences if _busy(e)]
    except CalendarError:
        raise
    except Exception as exc:  # parser errors quote the calendar's text: keep only their type
        raise CalendarError(f"the calendar is not readable as ICS ({type(exc).__name__})") from None
    if not calendars:
        raise CalendarError("the link does not lead to an ICS calendar")
    return BusyTimes.build(spans, start, end)


def _usable(event: Any) -> bool:
    """False for an event that cannot be expanded (no start, broken fields) or that repeats within the day."""
    try:
        _ = event["DTSTART"].dt
        rules = event.get("RRULE", [])
        freqs = [f for r in (rules if isinstance(rules, list) else [rules]) for f in r.get("FREQ", [])]
    except Exception:  # the parser keeps broken fields and raises when they are used
        return False
    return not any(str(f).upper() in SUB_DAILY for f in freqs)


def _busy(event: Any) -> bool:
    """Checked per occurrence, after expansion, so one cancelled or free occurrence hides only itself."""

    def field(name: str) -> str:
        return str(event.get(name, "")).upper()

    return (
        field("TRANSP") != "TRANSPARENT"
        and field("STATUS") != "CANCELLED"
        and field("X-MICROSOFT-CDO-BUSYSTATUS") != "FREE"
    )


def _utc(value: date | datetime, tz: tzinfo) -> datetime:
    if not isinstance(value, datetime):
        value = datetime(value.year, value.month, value.day, tzinfo=tz)
    return (value if value.tzinfo else value.replace(tzinfo=tz)).astimezone(UTC)
