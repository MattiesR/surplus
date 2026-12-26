# 0068 — At most two new ideas per run

- Status: accepted · Date: 2026-12-26

## Context
Agents proposed 142 tasks that nobody accepted or declined, more than a user reads. Runs suggested up to five each, only exactly equal titles
were recognised, and agents did not know what was in the backlog. The rules also made every run in a project without a test command
suggest one: two projects had 14 of those.

## Decision
- A run adds at most two new proposals, the most useful first. The parts of a split task are not limited.
- Titles that share at least three quarters of their words are the same task, also when that task is done. Titles with different numbers
  ("part 1", "part 2") never are. For the parts of a split task only the same title counts.
- The prompt lists the titles of the open tasks and proposals (at most 120) and says not to suggest them again.
- A test command is asked for only when no open task mentions one.

## Consequences
- Now and then a useful third idea is lost; the server log names it.
- Proposals that exist already are the user's and stay.
