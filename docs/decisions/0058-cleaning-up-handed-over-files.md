# 0058 — Files from runs are deleted after 90 days

- Status: accepted · Date: 2026-12-25 · Completes ADR 0056

## Context
A run can hand over up to 100 MB, kept in the project's `.surplus/runs/media/r<id>/`, and nothing removed it. Runs that failed or were
cancelled also kept their own `/media` folder in Surplus's data folder. Deleting cannot be undone, so the rule must be easy to predict.

## Decision
`surplus/cleanup.py` runs in the collector's loop, at startup and then once a day. It deletes a run's files only if all of this holds:
1. The folder is named `r<id>`, and that run is in the database, for this project.
2. The run is over (a state in `TERMINAL`). A run that waits for review keeps its files.
3. Nothing happened to the run for 90 days, by `run.updated_at`: a merge, a discard or a rating starts the time again.
4. Every question of the run is answered in `decisions.md`. If that cannot be read, the files stay.

Anything unclear stays. Links in the project's folder are never followed: each part of the path is opened with `O_NOFOLLOW`.

## Alternatives
- **A size limit per project, oldest first:** a few videos could then delete files the user saw last week.
- **Delete at merge or discard:** the files are often the record of why an option was chosen.
- **Ask before deleting:** one more thing to deal with, for files nobody opened for three months.

## Consequences
- Reports stay, in the database and as Markdown; their links to deleted files are dead. The API answers 404 and says why. The page that
  will show the files must handle that.
- 90 days (`cleanup.KEEP`) is not a setting. The first files are from 2026-12-25, so nothing is deleted before the end of March 2027.
- Projects that were removed from Surplus, or whose folder is missing, are not cleaned up.
- Reference files (ADR 0057) come from the user and are never deleted this way.
