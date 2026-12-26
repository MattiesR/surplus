# 0053 — The dashboard says when Surplus needs a restart

- Status: accepted, point 4 replaced by ADR 0061 · Date: 2026-12-25 · Task: T-176

## Context
Surplus is a project of itself. A merge into its own repository changes the files under a running server, which keeps the code it
started with. Nothing said that a merged change was not active yet.

## Options
1. **Remember the merge**: set a flag when `RunService.merge` merges into Surplus's own folder. It misses merges and pulls done by hand,
   and also asks for a restart after a change to the docs.
2. **Compare commits**: the commit at startup with the current one. It has the same problem with docs, and misses uncommitted edits.
3. **Compare contents**: hash the files a running server has loaded, at startup and on each status request.

## Decision
Option 3 (`surplus/source.py`).

1. The hash covers every `*.py` and `*.j2` file of the package, and `uv.lock`, because the service installs packages at each start
   (ADR 0019). The built pages in `static/` are left out: they are served from disk.
2. `GET /api/status` has `restart`: null, or how this server was started and how many agent runs are active.
3. The Dashboard page shows a note with the command. It also says when a restart would end active runs early.
4. Surplus only shows the note. It does not restart by itself, and there is no button for it.

## Consequences
- The note goes away after the restart, and also when the change is reverted.
- A changed comment counts as a change too.
- Hashing takes about 5 ms per status request.
- A merge that only changes `frontend/` shows no note: it needs `make build`, not a restart. Nothing in the dashboard says so yet.
