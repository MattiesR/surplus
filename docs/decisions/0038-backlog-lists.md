# 0038 — The backlog as three lists, in one file

- Status: accepted · Date: 2026-12-22

## Context
Every run ticks off a task and adds suggestions, so the Backlog tab became one long list that mixed finished tasks,
agents' proposals and tasks waiting to run. The user asked for an archive, a place for proposals, and finished tasks
kept apart from waiting ones.

## Decision
1. **The Backlog tab has three lists:** *To do* (open and accepted, including blocked), *Proposals* (open, `proposed`) and
   *Done*. Each has its own address (`/projects/<id>/backlog[/proposals|/done]`) and count. A task is in exactly one.
2. **They are views of one `backlog.md`.** No line moves to another file. New ids are the highest id in the file plus one,
   so removing finished tasks would let an id be used twice, while runs and decisions refer to tasks by id.
   Unticking a task brings it back.
3. **Only *To do* can be reordered**, because only its order decides what runs. Moving a task leaves the hidden tasks in
   their places in the file.
4. **The count on the tab is *To do* only**, the same as "open" on the project card. Proposals used to be included.

## Consequences
- `backlog.md` itself still grows; "Edit as text" shows all of it.
- *Done* is ordered by task number, newest first: the file does not record when a task was finished.
- The Review page's Ideas and the Proposals list show the same tasks (ADR 0036); accepting in one empties the other.
- In *Proposals* the checkbox selects, for accepting or deleting several at once (T-075); a *Done* button marks one finished.
  `POST /backlog/proposals` makes it one edit, and refuses all of it when one is no longer an open proposal.
