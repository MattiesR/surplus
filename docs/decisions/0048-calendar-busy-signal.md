# 0048 — The user's calendar as an optional input of the v2 forecast

- Status: accepted · Date: 2026-12-23 · Backlog T-042 · Extends ADR 0028, 0029 and 0031

## Context
Plan §6.2 lists "an optional calendar busy/free signal (ICS URL)" among the v2 features. ADR 0028 left it out, because there
was no data source. The task had no acceptance criteria. These were used: off by default; read-only; no calendar content kept
or shown; the forecast without a calendar is unchanged; a calendar can never put a forecast live that the gate did not judge.

## Decision
1. **Source.** One private ICS link in `secrets.env` (`CALENDAR_ICS_URL`, set with `surplus calendar url`). HTTPS only, also
   after redirects; `webcal://` is read as HTTPS. Surplus sends one GET an hour and nothing else. The link is a secret: it
   is never logged, shown or returned by the API, and error texts never quote it or the calendar.
2. **Only busy times are kept** (`predictor/busy.py`), and only in memory. Busy means what calendar apps show as busy: not marked
   free, not cancelled. All-day events count when they are marked busy.
3. **Libraries.** `icalendar` and `recurring-ical-events` expand recurring events with their exceptions and time zones, including
   Outlook's zone names. That is too easy to get wrong by hand. Events that repeat within the day, and events with broken
   fields, are left out. A download is limited to 10 MB and about 30 seconds.
4. **Its own loop** (`collector/calendar_feed.py`). The collector's tick also drives the kill switch, so a slow calendar server must
   not hold it up. A failed read is retried after 15 minutes. After 24 hours without a successful read the calendar is not used.
5. **One feature:** the share of the target slot that is busy (0-1), or -1 where the calendar says nothing. Some calendars publish
   only the recent past, so the time before the first busy event is unknown, not free. The model learns what busy means for this
   user; Surplus does not assume that a meeting means no usage.
6. **The backtest decides.** With a calendar, v2 is scored twice on the same slots: `v2` as before, and `v2_calendar`. The calendar is
   used only where its loss is strictly lower than plain v2's. That variant then has to pass the unchanged gate of ADR 0029.
7. **The live variant is the judged one.** The setting `calendar_scored` holds a fingerprint (a shortened SHA-256) of the link the
   latest backtest used. Another link is not used until a backtest scored it; that backtest runs as soon as the calendar is read,
   not only at the daily time. If the calendar drops out between two verdicts, the plan uses v1 for at most 15 minutes.

No migration: `forecast_backtest.model` is free text and the fingerprint is a setting.

## Consequences
- Nothing changes for a user without a calendar, or while v1 is live, except the extra row on the backtest card.
- **Known limit: a small look-ahead.** An ICS link shows the calendar as it is now. For past slots, the backtest therefore also
  knows appointments that were added late or moved afterwards, so `v2_calendar` can look a little better than it was. "v2 as
  stored" (ADR 0028) shows what the live forecasts were really worth. Recording busy times as they were known in advance would
  remove the look-ahead, but the calendar could then not be judged for its first weeks.
- With a calendar, the daily backtest fits v2 twice, which takes a few seconds more.
- The calendar only changes the forecast. It never blocks or allows runs; quiet hours and holiday mode do that (ADR 0030).
- One hourly calendar only. The on-demand calendar of ADR 0049 is separate: another link, and other rules. `VFREEBUSY` entries are not read.
- The runner, the sandbox and the chat are unchanged, and agents never get the link.
