# 0037 — Merge solves what is in the way

- Status: accepted · Date: 2026-12-22

## Context
Pressing Merge often ended in an error. Any uncommitted file in the project blocked it, even one the work did not touch.
Behind that, most waiting runs conflicted with newer commits. The user wants Claude to solve this without them.

## Decision
1. **Uncommitted work blocks nothing it does not touch.** `git merge-tree` predicts the result before any file changes.
   Edits in the same file that combine cleanly are put back after the merge, still uncommitted.
2. **When they do not combine, Surplus asks once** to commit just those files, then goes on. It never commits the user's work
   unasked. Untracked and ignored files count too: git would overwrite ignored ones silently.
3. **Another branch checked out:** the target branch is moved without touching the working tree.
4. **Commit conflicts go to an agent.** A run with `mode = "merge"` starts in the usual sandbox with the merge already
   begun by Surplus. The user's Merge is remembered on the run (`resolution = "merging"`), survives a restart and waits for
   pause, limits and a free slot. The dispatcher carries on with it before it starts new automatic runs.
5. **Surplus finishes the merge itself only when** the agent completed, the approved commits are in the result, no conflict
   markers are left, the tests pass and only files with conflicts changed. Otherwise the combined run waits in Review
   with the reason.
6. **Never by itself for Surplus's own source:** merged code runs on the host, outside the sandbox (ADR 0006).

## Consequences
- The user's Merge stays the approval; an agent never decides to merge. Solving a conflict uses quota like any run.
- A merge or rebase the user has in progress is still refused, and never aborted.
- `surplus runs merge` only names the conflict: the command ends before an agent could finish.
