# 0061 — Surplus restarts itself for its own new code

- Status: accepted · Date: 2026-12-26 · Task: T-172 · Replaces point 4 of ADR 0053 · Extends ADR 0019

## Context
After a merge into Surplus's own repository, the server keeps running its old code until someone restarts it (ADR 0053). Until then, new
runs work with the old rules and prompts, and nobody may be at the PC to type the command.

## Decision
1. **Committed code counts.** At startup the server remembers git's hashes of the package's `*.py` and `*.j2` files (migrations are
   `*.py`) and of `uv.lock`, both on disk and in `HEAD`. There is new code when `HEAD` holds something else than both. Half-saved
   edits, docs, tests and a commit of what already runs do not count. Edits that are not committed still give the note of ADR 0053.
2. **No run starts on old code**, by hand, automatically, as a continuation or to combine work for a merge. `RunService` checks it for all of
   them; the dispatcher's guard gives it as its reason. Runs that already work finish normally. This also holds for a manual `surplus serve`.
3. **The restart** (`surplus/restart.py`, its own loop every 15 s) waits until agent runs, merges and chat answers have ended, and then runs
   `systemctl --user --no-block restart surplus.service`. From that moment no new merge or chat answer begins. Merges that wait for
   an agent are stored, and the new server goes on with them.
4. **Only as the service** (`SURPLUS_SERVICE`). `Restart=on-failure` does not start a server again that ended normally, and nothing at all restarts a
   `surplus serve` in a terminal. That one only says that it needs a restart.
5. **The new code is tried first** in a separate process: `python -m surplus.startcheck` imports every module and runs the migrations on a
   temporary database, because two merged runs that each add a migration import fine but cannot start. If it fails, the old server keeps
   running and shows the reason. It tries again after 10 minutes, since a package may only have failed to download.
6. **New packages** are tried in a temporary environment (`uv run --isolated --frozen`). Installing them in the real one would change the packages
   under the running server. The service installs them at its start (ADR 0019).
7. **Once per code version.** The version is stored in the database before systemd is asked. If the restart does not happen or fails, Surplus does not
   try that version again, and the dashboard gives the command.
8. **Uncommitted changes in these files** stop the automatic restart: a restart loads what is on disk, so it would start unfinished work.

## Consequences
- A failed check or uncommitted changes also hold back all runs until the user acts. That is the safe side, and the dashboard, the run dialog
  and Telegram's status say why.
- Undoing the merge ends the block at once, without a restart. If the same version is merged again after Surplus already restarted for it, the user
  restarts by hand.
- Without a git checkout nothing is blocked or restarted; only the note appears.
- The check proves that the code can start, not that it works. Reviewing merges into Surplus stays as important as before.
- A change that only touches `frontend/` still needs `make build` (ADR 0053).
- An older server calls `surplus.startcheck` in newer code, so that name has to stay.
