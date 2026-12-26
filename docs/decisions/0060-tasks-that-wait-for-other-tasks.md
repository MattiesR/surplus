# 0060 — Tasks that wait for other tasks

- Status: accepted · Date: 2026-12-26 · Task: T-156 · Extends ADR 0016, ADR 0039

## Context
Some tasks can only start when the work of another one is in the project. Until now that was written in the title ("After … is merged: …"),
which Surplus does not read: T-162 was started several times too early, and each run could only report that. `blocked` stops
this, but the user has to set and remove it by hand.

## Decision
1. **Syntax.** `after` comes last between the brackets of a task in `backlog.md`: `- [ ] T-013 (P2, ~S, after T-007, T-012) Title`.
   One place is allowed, so parsing and writing back stay byte for byte the same. Files without it do not change.
2. **Finished means done and merged.** Surplus ticks a task off when its tests pass, before the user merges it, and a new run
   starts from the merged code. A dependency therefore counts only when the task is done *and* no run of it is working or waiting for
   merge or discard.
3. **Only automatic runs wait.** Selection skips the task and gives the reason, and `RunService.start` checks again. "Run" on the Backlog tab
   warns and still starts: the user may know better.
4. **When only the user's review is missing,** the task counts as waiting for the user, so the "agents wait for you" banner links to that run.
5. **Mistakes are errors.** An unknown id, a task that waits for itself and a circle are errors with their line number, like a duplicate id:
   until it is fixed, no task of that project starts. Surplus's own edits are checked before they are written.
6. **Deleting** a task is refused while an open task waits for it. Finished tasks forget it.
7. **Drafts and proposals** have no ids yet, so they can also name each other by place: `#1` is the first task in the same chat block or the
   same list of suggestions. A chat draft cannot be added without the draft it waits for. If an agent's suggestion names something
   impossible, the proposal is still added, with a note about what was left out.

## Consequences
- Discarding a run leaves its task ticked off, as before. A task that depends on it can then start; untick the first one to prevent that.
- Titles are never interpreted. The Backlog tab only points out open tasks without a dependency whose
  title starts like "After … is merged" or "After …: ".
- Dependencies work within one project only.
- No database change: `backlog.md` stays the only place where dependencies are stored.
