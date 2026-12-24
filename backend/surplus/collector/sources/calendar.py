"""The user's calendar as busy times (plan §6.2, ADR 0049): one ICS download, only when the user asks for it.

- **The link is a secret.** `ICS_URL` in `secrets.env` (`surplus calendar url --on-demand`): whoever has a
  calendar's private link can read the calendar. It is never logged, printed or returned by the API, and
  error texts never carry it.
- **HTTPS only**, also after a redirect. `webcal://` is the same thing under another name.
- **Only times leave this module.** Titles, places, people and notes are dropped while reading.
- **The file is untrusted**: its size, the number of events and the repeat rules are limited, and an event
  that cannot be read is skipped.

Busy = an event with a start and end time that is not cancelled and not marked "free". All-day events do not
count: they say something about a day (a birthday, a trip), not about hours.

The calendar that is read every hour is another opt-in, with its own link and rules: `ics.py` (ADR 0048).
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import datetime, timedelta, tzinfo
from urllib.parse import urljoin, urlsplit

import httpx
import icalendar
import recurring_ical_events
import structlog

from surplus.predictor.context import BusySpan, Calendar, merge_spans

logging.getLogger("httpx").setLevel(logging.WARNING)  # its INFO lines print the URL

log = structlog.get_logger(__name__)

PAST = timedelta(weeks=8)  # as far back as the forecast models read (FORECAST_HISTORY)
AHEAD = timedelta(weeks=12)  # the user fetches by hand, so one fetch should last a while
MAX_BYTES = 10_000_000
MAX_EVENTS = 20_000
MAX_REDIRECTS = 3
# A repeat rule finer than a day is no meeting, and expanding it could take forever.
FREQUENCIES = {"DAILY", "WEEKLY", "MONTHLY", "YEARLY"}


class CalendarError(Exception):
    """A failed fetch. Its text never contains the link or anything from the calendar."""


def parse_url(url: str) -> str:
    """The https:// form of a calendar link. Errors never repeat the link."""
    text = url.strip()
    if text.lower().startswith("webcal://"):
        text = "https://" + text[len("webcal://") :]
    try:
        parts = urlsplit(text)
        host = parts.hostname
        _ = parts.port  # raises on a bad port
    except ValueError:
        raise ValueError("not a URL") from None
    if parts.scheme != "https":
        raise ValueError("use an https:// (or webcal://) link, so the calendar is encrypted on its way")
    if not host:
        raise ValueError("the link has no host")
    return text


def download(url: str, client: httpx.Client | None = None) -> bytes:
    own = client is None
    http = client or httpx.Client(timeout=httpx.Timeout(20, connect=10))
    try:
        target = parse_url(url)
        for _ in range(MAX_REDIRECTS + 1):
            with http.stream("GET", target, follow_redirects=False) as resp:
                if resp.is_redirect:
                    target = parse_url(urljoin(target, resp.headers["location"]))
                    continue
                if not resp.is_success:
                    raise CalendarError(f"the calendar server answered HTTP {resp.status_code}")
                body = bytearray()
                for chunk in resp.iter_bytes():
                    body += chunk
                    if len(body) > MAX_BYTES:
                        raise CalendarError(f"the calendar is larger than {MAX_BYTES // 1_000_000} MB")
                return bytes(body)
        raise CalendarError("the calendar link redirects too often")
    except CalendarError:
        raise
    except ValueError as exc:  # parse_url's own texts
        raise CalendarError(f"the calendar link does not work: {exc}") from None
    except Exception as exc:  # any other error text may carry the link: keep only its type
        raise CalendarError(f"the calendar could not be fetched ({type(exc).__name__})") from None
    finally:
        if own:
            http.close()


def _usable(event: icalendar.cal.Component) -> bool:
    """Can this event be read, and its series expanded safely?"""
    try:
        return _expandable(event)
    except Exception:  # icalendar raises its own errors for broken values when they are read
        return False


def _expandable(event: icalendar.cal.Component) -> bool:
    if event.get("DTSTART") is None:
        return False
    if str(event.get("STATUS", "")).upper() == "CANCELLED":
        # A cancelled single date of a series must stay: it replaces that date. It is dropped after expanding.
        return event.get("RECURRENCE-ID") is not None
    rules = event.get("RRULE", [])
    for rule in rules if isinstance(rules, list) else [rules]:
        if any(int(n) < 1 for n in rule.get("INTERVAL", [])):
            return False
        if not {str(f).upper() for f in rule.get("FREQ", [])} <= FREQUENCIES:
            return False
        if any(rule.get(part) for part in ("BYHOUR", "BYMINUTE", "BYSECOND")):
            return False
    return True


def _span(event: icalendar.cal.Component, tz: tzinfo) -> BusySpan | None:
    if str(event.get("STATUS", "")).upper() == "CANCELLED":
        return None
    if str(event.get("TRANSP", "")).upper() == "TRANSPARENT":
        return None
    start, end = event.decoded("DTSTART"), event.decoded("DTEND")
    if not isinstance(start, datetime) or not isinstance(end, datetime):
        return None  # all day
    # "Floating" times have no zone: they mean the user's local time.
    start = start if start.tzinfo else start.replace(tzinfo=tz)
    end = end if end.tzinfo else end.replace(tzinfo=tz)
    return BusySpan(start, end)


def busy_spans(ics: bytes, start: datetime, end: datetime, tz: tzinfo) -> tuple[BusySpan, ...]:
    """The busy times in [start, end) of an ICS file. Raises CalendarError when it is not one."""
    try:
        calendar = icalendar.Calendar.from_ical(ics)
        if not isinstance(calendar, icalendar.Calendar):
            raise TypeError
        events = calendar.walk("VEVENT")
    except Exception:
        raise CalendarError("the link does not return a calendar (ICS) file") from None
    if len(events) > MAX_EVENTS:
        raise CalendarError(f"the calendar has more than {MAX_EVENTS} events")
    calendar.subcomponents = [c for c in calendar.subcomponents if c.name != "VEVENT" or _usable(c)]
    try:
        found = recurring_ical_events.of(calendar, skip_bad_series=True).between(start, end)
    except Exception:
        raise CalendarError("the calendar's repeating events could not be read") from None
    spans: list[BusySpan] = []
    skipped = 0
    for event in found:
        try:
            span = _span(event, tz)
        except (KeyError, AttributeError, TypeError, ValueError, OverflowError):
            skipped += 1
            continue
        if span is not None and span.start < span.end:
            spans.append(span)
    if skipped:
        log.warning("calendar.events_skipped", count=skipped)
    return merge_spans(spans, start, end)


def fetch(url: str, now: datetime, tz: tzinfo, get: Callable[[str], bytes] = download) -> Calendar:
    start, end = now - PAST, now + AHEAD
    return Calendar(now, start, end, busy_spans(get(url), start, end, tz))
