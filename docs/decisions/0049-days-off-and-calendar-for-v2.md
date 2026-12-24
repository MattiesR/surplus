# 0049 — Days off and calendar busy times for the v2 forecast

- Status: accepted · Date: 2026-12-23 · Backlog T-033 (plan §6.2) · Next to ADR 0048

## Context
Plan §6.2 lists a holiday flag and an optional calendar busy/free signal (ICS URL) among v2's features. ADR 0028 left both
out because there was no data source. The owner decided (r18): days off are date ranges the user enters, with no external
lookup; the calendar is fetched on demand only; and it may only raise the P90.

## Decision
1. **Days off** are a list of local dates in the `setting` table (`days_off`), past ones included, because v2 can only learn
   from past days off. v2 gets one feature: is the target slot's local date a day off? What it does to the forecast, up or
   down, is learned; without a past day off in the history it does nothing.
2. **Separate from holiday mode** (ADR 0030). Holiday mode decides whether agents may run, holds one current or coming range,
   and was accepted as not changing the forecast. Setting it does not mark days off.
3. **Calendar link.** `ICS_URL` in `secrets.env`, set with `surplus calendar url --on-demand`. The link is a secret, so it is never
   logged, printed or returned, and it cannot be entered in the dashboard. HTTPS only, also after a redirect.
4. **On demand only.** *Refresh calendar* on the dashboard or `surplus calendar refresh` fetches this calendar; nothing else does. One
   fetch covers 8 weeks back (what the models read) and 12 weeks ahead, and replaces the last one. A failed fetch keeps
   the last one.
5. **Only times are kept** (`calendar_busy`): merged busy spans. Titles, places and people are dropped while reading. Busy
   means an event with a start and end time, not cancelled and not marked "free". All-day events do not count.
6. **Only raises.** With busy slots in the training data, v2 fits a second P90 booster that also sees "busy", and uses the
   higher of the two P90s. A single booster would not do: it would lower free slots compared with a forecast without the
   calendar. The P50 ignores the calendar.
7. **The gate sees the same model.** The backtest uses the days off and the calendar too, so v2 is live only while it beats
   v1 with them (ADR 0029). The live booster is refitted at once when either changes.
8. **Packages.** `icalendar` (BSD) and `recurring-ical-events` (LGPL-3.0) read the file. Repeat rules, moved dates and
   Outlook's time-zone names are easy to get wrong by hand. The file is untrusted: 10 MB and 20,000 events at most, no
   repeat rules finer than a day, and events that cannot be read are skipped.
9. **Next to the hourly calendar (ADR 0048, T-042).** Both were built at the same time, with opposite rules: that one is read
   every hour, kept in memory, and may lower the forecast when the backtest says it helps. Both stay, each off until its own
   link is stored, and each with its own rules. `surplus calendar url` sets the hourly link, `--on-demand` this one;
   `surplus calendar off` removes both. Days off and this calendar are inputs of both backtest variants, `v2` and
   `v2_calendar`; within a variant, this calendar only raises the P90.

## Consequences
- With both links set, this calendar's score can change which variant is live, and the hourly calendar may lower the P90.
  Set only one of the two. Whether Surplus should keep both is an open question for the owner.
- v1, and so the plan of a user who never promoted v2, does not change.
- Until the next backtest (daily, or *Run now*), a changed list is live without having been scored. The calendar can only
  make the plan more careful in that time; a day off can also lower the forecast, if past days off were quieter.
- Small look-ahead in the backtest: past origins see the days off and events as they are known today.
- Meetings added after the last fetch are missing until the next one. The card shows when it was fetched.
