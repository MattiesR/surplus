# 0040 — One short message when Claude reports no reset time after a reset

- Status: accepted · Date: 2026-12-23 · Backlog T-079 · Amends ADR 0002 and plan §2.3

## Context
Surplus reads reset times with the zero-quota `get_usage` probe (ADR 0002). After a reset, on schedule or early because
Claude reset the limits, no window may be open until somebody sends a message. The probe then has no reset time to report
(the open question in `docs/spikes/reset-times.md`). Without one there is no plan, without a plan no automatic run
starts, and without a run no message opens the window: Surplus waited until the user came back. The user asked to
"probe the reset time with a claude message when credit resets hit".

Plan §2.3 said that Surplus never starts windows itself. This changes that, for this one case.

## Decision
1. When a probe shows that the 5-hour or weekly window ended and Claude has not reported the next reset time, Surplus sends
   **one short message** (`collector/sources/message.py`) and probes again. Unreported means: the reading has no reset
   time, or its reset time passed and a probe at least 3 minutes later brought nothing newer. Reset times are still only
   read from Claude: from the probe, or from the answer's own `rate_limit_event` if the probe does not show it yet.
2. **Only when that is all that blocks an automatic run**: automatic runs are on, no pause, no quiet hours or holiday
   block, the user is not active (or allows runs while active), no run is going, a task is ready to start, and the week is
   below the weekly target. The last rule also keeps the message from spending paid extra usage.
3. **At most one per hour**, failed ones included. The time is stored before sending, so a restart does not repeat it. A free
   probe right before it confirms that it is still needed, and that the login is a subscription.
4. **As small as possible:** Haiku, one turn, no tools, a one-line system prompt, no user settings, hooks or MCP servers, an
   empty folder. API keys and tokens in Surplus's environment are dropped, as in the help chat.
5. **The session is not saved.** A saved one would count as the user working and hold back the very runs it is for (kill
   switch). Its tokens are stored as Surplus's own usage instead.
6. **On by default**, with a switch: the dashboard's "Ask Claude for the reset time" or `surplus reset-message off`. The user
   asked for it, and it does nothing until automatic runs, themselves opt-in, are on. The dashboard shows when the last one
   was sent and what went wrong with it.

## Consequences
- The 5-hour window then starts when an agent could use it, not when the user first writes. If the user comes back later,
  part of that window has already passed, and so it also resets sooner.
- With automatic runs off nothing changes: the reset time appears after the user's next message.
- It takes up to 20 minutes to notice an early reset (the 15-minute probe), about 5 for one on schedule.
- Not verified against the real service, because runs may not spend quota: what the probe reports in a closed window. Both
  known possibilities (no reset time, bucket left out) are handled and tested with fakes.
