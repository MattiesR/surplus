# 0062 — Run clones do not stay on the disk

- Status: accepted · Date: 2026-12-26 · Adds to ADR 0006 and ADR 0058

## Context
Every run works in its own clone, with its own `.venv` and `node_modules`: often 500 MB. A clone was only deleted at merge or discard. Runs
that waited for review kept theirs, each run that combined conflicts added one, and failed and cancelled runs kept theirs for ever.
On a real computer 58 clones held 15.6 GB, and the disk was 99% full.

## Decision
1. When a run ends and waits for review, its clone is deleted as soon as its branch is in the project. Review, merge, combine and continue
   all start from the project's branch. If the branch could not be fetched, the clone stays: it is the only copy.
2. Clones of failed and cancelled runs go 7 days after the run's last change (`cleanup.KEEP_CLONE`), in the daily cleanup.
3. After a crash, the new commits of a *continued* run are now fetched too. Before, git refused because the branch already existed.

4. In those clones, installed packages (`node_modules`, and folders with a `pyvenv.cfg`) already go in the first daily cleanup, at least
   an hour after the run's last change (added 2026-12-27). They are most of the space, and `npm` and `uv` can install them again.

## Consequences
- Files that git ignores in a clone, such as downloaded data, are gone when the run ends. Before, they went at merge or discard.
- Clones of runs that already waited for review before this change go at merge or discard, as before.
- Logs, repository backups (`snapshot.bundle`) and session files stay: about 2 MB per run.
