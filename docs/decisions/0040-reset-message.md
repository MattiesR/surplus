# 0040 — One short message when Claude reports no reset time after a reset

- Status: accepted · Date: 2026-12-23 · Backlog T-079, widened by T-106 · Amends ADR 0002 and plan §2.3

## Context
Surplus reads reset times with the zero-quota `get_usage` probe (ADR 0002). After a reset, on schedule or early because
Claude reset the limits, no window may be open until somebody sends a message. The probe then has no reset time to report
(the open question in `docs/spikes/reset-times.md`). Without one there is no plan, without a plan no automatic run
starts, and without a run no message opens the window: Surplus waited until the user came back. The user asked to
"probe the reset time with a claude message when credit resets hit".

Plan §2.3 said that Surplus never starts windows itself. This changes that, for this one case.

**Widened on 2026-12-23 (T-106).** The first version sent the message only when the missing reset time was all that
blocked an automatic run. The user then answered (r53 Q1 and Q2): on by default "always until i turn it off", and
"after every reset that leaves the reset time unknown", also when automatic runs are off or no task is ready.

## Decision
1. When a probe shows that the 5-hour or weekly window ended and Claude has not reported the next reset time, Surplus sends
   **one short message** (`collector/sources/message.py`) and probes again. Unreported means: the reading has no reset
   time, or its reset time passed and a probe at least 3 minutes later brought nothing newer. Reset times are still only
   read from Claude: from the probe, or from the answer's own `rate_limit_event` if the probe does not show it yet.
2. **After every reset that leaves the time unknown**, whatever the agents may do: automatic runs, a pause, quiet hours, a
   holiday, the user's activity, runs that are going, the backlog and the weekly target do not hold it back. Those rules
   are about runs, and this is not one: it starts no run, and the guard rails still decide about those. One exception:
   while the 5-hour or weekly limit is at 100%, nothing is sent, because Claude would refuse the message or bill it as
   paid extra usage.
3. **At most one per hour**, failed ones included. The time is stored before sending, so a restart does not repeat it. A free
   probe right before it confirms that it is still needed (the user or a run may have opened the window), and that the
   login is a subscription: on an API key nothing is ever sent.
4. **As small as possible:** Haiku, one turn, no tools, a one-line system prompt, no user settings, hooks or MCP servers, an
   empty folder. API keys and tokens in Surplus's environment are dropped, as in the help chat.
5. **The session is not saved.** A saved one would count as the user working and hold back the very runs it is for (kill
   switch). Its tokens are stored as Surplus's own usage instead.
6. **On by default** until the user turns it off: the dashboard's "Ask Claude for the reset time" or `surplus reset-message
   off`. This is the only setting that matters. The dashboard shows when the last one was sent and what went wrong with it.

## Consequences
- While Surplus runs, a 5-hour window is nearly always open, and the dashboard nearly always shows a reset time. That is up
  to about five tiny messages a day, also on days without agent work.
- A 5-hour window then starts soon after the previous one ended, not when the user first writes. If the user comes back
  later, part of that window has already passed, and so it also resets sooner.
- A pause no longer means that Surplus uses no quota at all: `surplus reset-message off` is needed for that.
- It takes up to 20 minutes to notice an early reset (the 15-minute probe), about 5 for one on schedule.
- Not verified against the real service, because runs may not spend quota: what the probe reports in a closed window. Both
  known possibilities (no reset time, bucket left out) are handled and tested with fakes.
