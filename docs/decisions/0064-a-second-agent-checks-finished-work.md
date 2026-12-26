# 0064 — A second agent checks finished work

- Status: accepted · Date: 2026-12-26 · Setting: `check_runs` in project.md, off by default

## Context
Finished runs wait for the user, who has to find out alone whether the work is right. Of 18 waiting runs, 14 had no test result. An
agent's own report is a claim by the one who made the mistakes.

## Decision
1. After the project's tests, a new Claude session (Sonnet, at most 30 turns and 15 minutes) tries the acceptance points in the run's own
   container. It gets the task, goals, decisions, the changes and the test result, but not the first agent's report.
2. It may fix clear, small mistakes in its own commits. They reach the project only when it finished properly and the tests did not get
   worse. Uncommitted changes are thrown away.
3. Surplus sets the verdict, not the checker: *ready* only when every point was tried and met, no problem is left and the tests do not
   fail. A checker that is stopped, crashes or gives no usable answer is *not checked*, never *ready*, and never fails the run.
4. The run's hard stops, the pause and quiet hours also stop the checker, although the run is then in the state `verifying`.
5. Only "work" runs that finished by themselves and made commits are checked, once.
6. Its cost is part of the run's spend, and is also stored apart (`spent_pct` in `run.check_json`).

## Consequences
- The verdict is advice. Nothing merges because of it, and a task is still ticked off by the tests alone.
- The container is the one the first agent worked in, so a check does not prove that the work runs elsewhere. Automatic merging should
  test in a fresh clone.
- If Surplus itself stops during a check, the run is marked interrupted, as it already was during the tests; its branch is saved.
