# 0066 — Fewer runs that only combine conflicts

- Status: accepted · Date: 2026-12-26 · Extends ADR 0037 and ADR 0016

## Context
87 of the first 234 runs only combined finished work with newer work, about 13% of the agents' usage. Recreating 80 of those conflicts in git
showed three causes. The shared changelog took part in 59 and was the only cause of 34 (solved by T-221). 40 combined a result
again that had become outdated: all waiting conflicts were combined at once, so each merge made the others outdated. And new runs
started on old code while finished work waited for the user.

## Decision
1. **One at a time.** Per project, an agent combines a run only when no other combined run works, or waits for the user and still merges
   cleanly. The run that waits says which one comes first. A combined run that itself conflicts again does not count: two of those
   would wait for each other forever.
2. **At most 3 tasks with unmerged commits per project** for automatic runs (`selection.MAX_TO_MERGE`). A finished run without commits does
   not count, and a run with its combined versions counts once. Runs that the user starts are not limited.
3. **The README** is changed only when the task asks for it, or when it would become wrong.

## Not chosen
- Predicting which files a task will change: nothing known before a run says so reliably.
- A git union merge for shared documents: it keeps both sides without asking, also when they contradict each other.

## Consequences
- Several conflicting runs take longer to get through, and each waits for the user where Surplus may not merge by itself.
- Usage can stay unused when every project waits for review. The Dashboard then says so, as for other waiting work.
- Runs that work side by side can still pass the limit by those already started.
