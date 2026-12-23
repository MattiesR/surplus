# 0026 — Telegram bot on the phone (Phase 6, first channel)

- Status: accepted · Date: 2026-12-16

## Context
The user chose Telegram as the phone channel (ADR 0015). On 2026-12-16 the agents sat idle for a whole
afternoon while the plan allowed 17.7 pp of the 5-hour window. Every open task was blocked by the user:

- 10 runs waited for review;
- the 3 open tasks each had a run waiting;
- 17 tasks were still `proposed`.

The dispatcher's reason named only the first skipped task. It never mentioned proposals, so the stall looked
like a planning problem. What the user needed was to review and accept from wherever they were.

## Decision
- **A Telegram bot in the server (`notify/`).** It uses long polling (`getUpdates`), so it needs no public
  URL, webhook or open port (plan §10.1). Only the Telegram adapter is built. The `TelegramApi` protocol is
  the seam for email and ntfy later.
- **The token.** `TELEGRAM_BOT_TOKEN` lives in `~/.config/surplus/secrets.env`.
  - `surplus telegram token` reads it hidden and writes the file at 0600.
  - The server reads it again before every poll, so adding or changing it needs no restart.
  - The token is in every request URL. httpx's request log is silenced, and errors are logged by type and
    status only, never with their text.
  - The token never reaches a run container: only `CLAUDE_CODE_OAUTH_TOKEN` is passed (ADR 0006).
- **Pairing (plan §10.3).**
  - A one-time code comes from the dashboard or `surplus telegram pair`. It is 8 characters from an alphabet
    without look-alikes. It is stored as a SHA-256 hash, valid for 10 minutes and single use, and burns after
    5 wrong tries.
  - Before pairing, the bot answers only `/start` and `/pair` in a private chat.
  - After pairing, it answers only the paired chat id *and* user id. Everything else, buttons included, gets
    no answer and is logged as `telegram.unauthorised`.
- **What it sends.**
  - `run.reported`: the summary, done and not-done lists, tests, spend, and Merge and Discard buttons.
  - Each open question is sent with its options as buttons, plus "Skip".
  - `project.paused`, when the circuit breaker pauses a project.
  - `dispatcher.idle`, only when the user can unblock something (runs to review, questions, proposals), and
    at most once per 6 hours.
- **What it accepts.**
  - `/status`, `/review`, `/proposals`, `/inbox`, `/pause [3h]`, `/resume`, `/unpair`, `/help`.
  - A text reply to a question message answers it.
  - A proposal can be *accepted* from the phone. Rejecting it deletes the task, so that stays in the
    dashboard, which asks first.
- **Merge and discard ask twice.**
  - The first button only asks.
  - The confirmation button carries its own expiry (5 minutes) and is checked against the server clock.
  - Discard asks too, because it deletes the agent's branch.
  - Both go through the same `RunService.merge/discard` as the dashboard, so the dirty-tree and no-commits
    checks still apply.
- **Callback data stays stateless and under 64 bytes.** Examples: `m:<run>`, `mc:<run>:<expires>`,
  `q:<run>:<Qn>:<i>`, `pa:<project>:<task>`, `c:<command>`. Anything else is refused. Buttons still work
  after a restart. The only in-memory state is the question-message map for text replies, which a restart
  loses: the bot then says to use `/inbox`.
- **The dispatcher's idle reason now counts its causes**, for example "nothing to run: 1 task waits for your
  review of a run; 17 proposed tasks wait for you to accept them". It also publishes `dispatcher.idle` with the
  counts.

## Added the same day: the bot's own clock (plan §10.2)
A once-a-minute timer (`notify/schedule.py`, pure) adds three things:
- **Daily digest, opt-in.**
  - Set it with `/digest 08:00` or `surplus telegram digest 08:00`; `/digest` alone sends one now.
  - It covers the last 24 h of runs (merged, to review, failed, spend), the week's use and reset, the plan's
    room left for agents, and what waits for the user.
  - It goes out once per local day, within 2 hours after the chosen time. A restart a little later still
    sends it; a server started in the evening does not send the morning one.
- **Question reminders.** At most one per project per day, only for questions older than a day. The first
  message about a question already went out with its run report.
- **Stale readings.** With no limit reading for more than 24 h, the bot says so once, then again when
  readings are back.

Also:
- **Failed runs** are reported (`run.changed` to `failed`), with the error.
- **"revise: …"** in reply to a run report adds a task to that project's backlog.
  - Its title is "Revise r17 (T-031): …" and its priority is P1.
  - It is not marked proposed, because the words are the user's.
  - The reply notes that the new run starts from the base branch, so the user should merge the first run if
    the revision builds on it.
- What was already sent (digest date, last reminder per project) is kept in the `setting` table, so a restart
  sends nothing twice. Unpairing clears it.

## Added later: a test message
`surplus telegram test` and `POST /api/telegram/test` (the Phone card's button) share `notify/ping.py`. They
send exactly one message to the paired chat, without a retry, and give up after 15 seconds. The caller only
triggers it: the chat and the text are fixed. The command calls Telegram itself, so it also works while the server
is down; sending does not disturb the server's long poll.

## Added later: 👍/👎 ratings (T-046)
- A run has one `rating`: `good`, `bad` or none (`run.rating`, migration 0010). It is the user's opinion only. It never
  merges, discards or changes the run's state, so the Telegram buttons work at once, without a confirmation.
- Any run that has ended can be rated, also after it was merged or discarded, and the rating can be changed. The
  dashboard can take it back too (press the chosen one again). In Telegram a second tap changes nothing, because a double
  tap on a phone is easily made.
- `r:<run>:g` and `r:<run>:b` are the buttons under a run report. The chosen one gets a check mark. They stay when
  Merge and Discard go.
- Rating publishes `run.rated`, not `run.changed`: the latter would send the "failed" alert of a failed run again.
- The digest counts the ratings of the runs it covers (the last 24 h), and leaves the line out when there are none.
- Ratings are not yet used for anything else, such as the next prompt or task selection.

## Not built yet (rest of Phase 6)
- Email (SMTP and IMAP replies). (ntfy came later: ADR 0032.)

## Consequences
- Merging from the phone runs host git in the project folder, the same as the dashboard's Merge. The
  confirmation step is the plan's "second confirmation".
- Anyone who gets the paired phone can control Surplus within these commands. `/unpair` or
  `surplus telegram unpair` ends that at once.
- Tests use a fake `TelegramApi` and `httpx.MockTransport`. No test reaches Telegram.
