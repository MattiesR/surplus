# 0036 — A Review page made for the phone

- Status: accepted · Date: 2026-12-22

## Context
The installed app (ADR 0035) showed the desktop dashboard on a small screen. The user wants to go through finished work
per project quickly, pick suggestions to improve it, and type or speak what should change.

## Decision
1. **One page, `/review`, with two views.** *Work done* lists runs that wait for a review, project by project. *Ideas* lists
   every task agents proposed, with the reason from the report that suggested it. `GET /api/review` returns both at once,
   so going to the next run is instant. The app starts here on a phone; phones get a tab bar at the bottom.
2. **Suggestions are the backlog's `proposed` tasks**, not a second list. Ticking one accepts it. Your own words become an open
   P1 task, as `revise:` does in Telegram (shared code: `surplus/review.py`).
3. **`POST /api/projects/{id}/improve` is one edit of backlog.md**: everything or nothing, so a retry never adds a task twice.
4. **Merge and send** merges first, so an agent that picks up the request starts from that work. If sending then fails, the
   screen stays with the text and offers to send it again. Merge and discard ask for confirmation; failing tests are named.
   A run without commits has nothing to merge: its main button only sends, without a question (T-185).
5. **Unsent choices and text are kept on the device** until they are sent or the run is discarded.
6. **Speech uses the browser's own recognition.** No audio reaches Surplus, and nothing is installed. The browser vendor
   (Apple, Google) may process the audio. Home Screen apps on an iPhone often refuse it; the page then points to the
   microphone on the keyboard, which works in every text box. A local speech model was left out: a large download for
   what the keyboard already does.

## Consequences
- Accepted tasks can start on their own when automatic runs are on; that is their purpose.
- A suggestion whose title was edited in backlog.md loses its reason and its link to the run, and shows only under Ideas.
