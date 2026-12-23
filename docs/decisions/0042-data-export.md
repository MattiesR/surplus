# 0042 — Data export

- Status: accepted · Date: 2026-12-23

## Context
Plan §11 and Phase 7 ask for a data export: limit readings, the hourly manual/agent/invisible split and runs, without tokens,
prompts or secrets. The split was only computed for the current week, on request, and is not stored.

## Decision
1. **One module, two shells.** `surplus/export.py` makes the files; `surplus export` writes them to a folder and
   `GET /api/export` streams them as a zip. CSV by default, JSON on request.
2. **An allow-list.** One Pydantic model per file names every exported field, so a new database column is not exported until
   someone adds it there. Left out on purpose: token counts, session ids, reports, error texts and file paths. Task titles are
   left out too, because a title can be a request the user typed, and branch names, because they are made from the title.
   `project_id` and `task_id` stay, so a run can still be looked up.
3. **The split covers every recorded week,** each in % of its own weekly limit, with the dashboard's calculation. Weeks come
   from the resets Claude reported (`reset_watcher.weekly_windows`); none is projected. When Claude moved a reset, the older
   week ends where the newer one starts.
4. **A week without a surface breakdown is left out,** rather than shown as zeros or guessed from logs.
5. **Nothing is overwritten by accident:** the CLI refuses when a file exists, unless `--force`.

## Consequences
- The zip is made while it is sent, so its size is not known beforehand and a browser shows no percentage.
- The hourly split can change slightly between exports for the current week, as on the dashboard: its hours are scaled to the
  newest reading.
