# Surplus — working notes for Claude Code

The build spec is `IMPLEMENTATION_PLAN.md`. Build phase by phase; a phase is done when its DoD is met,
`make check` is green, and it has a changelog entry (next paragraph). Ambiguity → choose the safer option (less quota,
fewer permissions, more user control) and record an ADR in `docs/decisions/NNNN-title.md`.

**Changelog:** add your entry as a new file `docs/changelog.d/T-123.md` (your task's number; form and other names in the `README.md` there).
Never edit `docs/changelog.md` and never run `make changelog` in a task's branch: runs that all edit that file conflict when they
are merged. `make changelog` joins the files into it, on `main` only.

## Status
- Phase 0: all spikes done (`docs/spikes/`). Phase 3 entry gate passed 2026-11-25: setup-token auth works in a
  rootless Podman container; isolation is container-only (ADR 0003); LAN blocked via internal network + egress proxy (ADR 0005).
- Phase 1 (skeleton + collector + minimal dashboard): done.
- Phase 2 (projects, md parsers, watcher, UI): done.
- Phase 3 (runner + sandbox, manual runs only): done.
- Phase 4 (predictor + optimizer): done. Cost model (ADR 0009), baseline (ADR 0010/0011), budget/planner
  (ADR 0012), simulator (ADR 0013, `surplus simulate`, runs in `make check`), guard rails (ADR 0014: kill
  switch, `surplus pause`, circuit breaker), live plan + timeline (`/api/plan`). Runs stay manual until Phase 5;
  the dispatcher already enforces pause and the kill switch.
- Phase 5 built: task selection (ADR 0016), automatic runs (ADR 0017, opt-in via `surplus auto on`, off by
  default), the Inbox (ADR 0018; answers live in decisions.md) and `surplus install` (ADR 0019, systemd user
  service). DoD still needs a week of real unattended running, which the user starts. Phase 6 (Telegram) is in progress.
- Plan §16 answered (ADR 0015): project model for auto runs, working hours set by the user (`surplus hours`),
  Telegram for Phase 6, no apt in agent containers.
- Weekly target (ADR 0021): `surplus target 100` lets the week end at 100% (default 90); above 90 only in
  the last 48 h, and the simulator must stay at 0 incidents for target 100. When quiet hours or a holiday close most of
  those, the sweep starts earlier, at most 96 h before the reset (ADR 0047, `planner.sweep_length`).
- Forecast backtest (ADR 0028): v1 fits store their next 5 h (`forecast` table, kept 8 weeks); a daily backtest scores v1
  against the numpy v2 booster (`predictor/contextual.py`) by pinball loss over 4 weeks. While v2 is live, the plan stores
  its next 5 h too (`model='v2'`, at most hourly), scored as `v2_stored` (only the time v2 was live, so the gate ignores it).
- Days off and on-demand calendar (ADR 0049, `predictor/context.py`): v2 only. Days off are user-entered dates (`surplus days-off`), separate
  from holiday mode. This calendar (`ICS_URL`, `surplus calendar url --on-demand`, `collector/sources/calendar.py`) is fetched
  only on demand, stores only busy times, and only raises the P90: the higher of the boosters with and without it. Never log the
  link or event texts. The hourly calendar (ADR 0048, below) is a separate opt-in with its own link; keep their rules apart.
- v2 promotion path (ADR 0029): `ContextualForecaster` seam; a promoted v2 forecasts only the next 5 h, and only
  while it wins a fresh 4-week backtest (≥ 500 slots). Promotion is by hand (dashboard/API); `surplus forecast-model v1` demotes.
  ADR 0031: `collector/contextual.py` (`CollectorContextual`) connects r14's booster; backtests store the slots they
  scored (migration 0009), and older backtests never qualify.
- Quiet hours and holiday mode (ADR 0030): only automatic runs; `surplus quiet|holiday`, pure check in
  `optimizer/quiet.py`, fed to `guard(modes_block=…)`. The planner knows them too (ADR 0043): `blocked_spans` →
  `PlanInputs.blocked`; closed windows get nothing, partly closed later ones their open share.
- Weekly cost filter measured (ADR 0033, `surplus simulate-cost-fit`): the ADR 0027 filter removes 35-54% of
  the chat-induced over-estimate with the surface breakdown and never under-estimates, but 15-min whole-percent
  windows keep every weekly fit low_confidence (R² ≤ 0.13); longer windows would make it trustworthy.
- Kill switch (ADR 0038): user activity only blocks new automatic runs; running ones keep to their absolute
  hard stops (with stale readings they still wrap up). Quiet hours and an empty plan stop them as always.
- Forecast (ADR 0022): log backfill for slots without readings; weekly need = next 5 h per-slot P90 + the
  highest same stretch of past weeks (`predictor/span.py`).
- Runs while active and parallel runs (ADR 0024), both opt-in: `surplus while-active on`, `surplus parallel N`
  (1-4). Parallel runs share one absolute hard stop; the dispatcher stops automatic runs when the plan runs
  out. Target-100 sweep floor is 0.20; the simulator must stay at 0 incidents for 4 runs + while-active.
- Forecast truth and risk (ADR 0025): the user's share never exceeds a reading's rise; the 5-hour → weekly
  conversion is measured from paired readings (it can be well below the prior of 0.2); `surplus forecast` picks the need quantile
  (cautious = default, balanced = P75, aggressive = median). `deadline-weeks` is a stress profile, not a 0-incident contract.
- Session in progress (ADR 0046, `predictor/session.py`, pure): while the user is active, their pace of the last hour is a
  floor under the forecast for the next 3 h (`PlanInputs.session_pace`). It only lowers agent room. Simulator seeds 19-21 pin it;
  rare incidents (3 in 200 seeds) remain where a session exceeds target 100's 2 pp reserve, also with one run.
- Phase 6 started: Telegram bot (ADR 0026, `notify/`). Long polling; token `TELEGRAM_BOT_TOKEN` in secrets.env
  (`surplus telegram token`), one-time pairing code, only the paired chat/user is answered. Merge/discard need
  a 5-minute confirmation. Timer (`notify/schedule.py`): opt-in daily digest, question reminders, stale-reading
  alert. ntfy (ADR 0032, `notify/ntfy.py`): opt-in one-way pushes when `NTFY_URL` is in secrets.env
  (`surplus ntfy url`), HTTPS only, the URL is never logged.
  Email (ADR 0044, `notify/email.py`): opt-in daily digest over SMTP (`SMTP_*` in secrets.env, `surplus email setup|digest`),
  outbound only; errors keep only the SMTP code, never the server's reply. `notify/digest.py` builds both digests.
- Kept going (T-023, ADR 0038): the dispatcher's tick sets `run.kept_going_at` once, for any run that works on next to an active user
  (`guard_rails.kept_going`, pure). Display only.
- Ratings: `run.rating` (good/bad/none) is opinion only, set through `RunService.rate`; it publishes `run.rated`, never
  `run.changed` (that would repeat the "failed" alert). Nothing else reads it yet.
- Phone access (ADR 0034, `phone.py`): `surplus phone on` puts `tailscale serve` in front of 127.0.0.1 and stores one
  `*.ts.net` host, checked live by `HostCheck` in `api/auth.py`. Never use `tailscale funnel`.
- Installed app (ADR 0035): PWA files in `frontend/public/` (`sw.js` caches nothing), Web Push in `notify/webpush.py`
  (extends `NtfyNotifier`). Chat turns run in the background (`ChatService.start`); pages follow them by turn id.
- Look (ADR 0063, the Calm theme): colours and shared classes are variables in `frontend/src/index.css`, light and dark after the system. The Dashboard
  shows one number, what needs the user and what works now; the plan and limits are folded away. Anything the user *sets* goes on `/settings`.
  A kind of use always has the same colour and pattern (`.u-you`, `.u-agents`, `.u-kept`, …). Never add up `manual_p90` over windows: they are busy cases.
- Review page (ADR 0036): `/review`, `api/review.py`; requests become tasks through `surplus/review.py` (shared with Telegram).
- Merge (ADR 0037): `gitops.merge` predicts problems with `git merge-tree` before touching files; `RunService.merge_or_fix`
  hands conflicts to a run with `mode="merge"`. It never finishes a merge into Surplus's own source by itself.
  One combining run per project at a time (ADR 0066, `RunService._comes_first`): an outdated result never holds others up, or they would
  wait for each other forever. Automatic runs skip a project with `selection.MAX_TO_MERGE` (3) tasks whose commits wait for the user.
- Dependencies (ADR 0060): `(P2, ~S, after T-007, T-012)` in backlog.md. Met only when the task is done *and* no run of it works or waits for
  review (`RunService.unmerged`), because a task is ticked off before its merge. Unknown ids and circles are parse errors.
- Backlog tab (ADR 0038): To do / Proposals / Done are views of one `backlog.md` (`frontend/src/lib/backlog.ts`); never move
  finished tasks out of the file, `next_id` counts on them.
- Help chat (ADR 0023): `POST /api/chat` runs the host CLI read-only (`--tools Read,Glob,Grep --restricted`) in
  this repo. Never add write or Bash tools to `chat/service.py`; project writes are user-applied proposals
  (description, goals, and new backlog tasks: ADR 0039). Project progress (ADR 0041, `chat/progress.py`, pure) travels in the
  `<surplus_state>` block; the server stores the chats (ADR 0049, `chat/store.py`, limits in `chat/history.py`), the
  browser only which one it showed last. If the CLI session is gone, a new one gets the stored earlier messages.
  The panel never opens by itself and never takes focus on a touch device.
  It also reads the source of the one project the chat is about (ADR 0050, `chat/source.py`): `SECRET_NAMES` become deny rules for
  every readable folder. `test_chat_source.py` checks them with the real CLI against a scripted API on localhost (no quota).
  When the CLI no longer has a chat's session, the same turn starts a new one from the chat's stored messages (ADR 0041).
- Planning a feature (ADR 0065): the chat asks all its questions first, then drafts tasks with `Decided: question → answer` lines.
  `ProjectService.add_tasks` stores those in decisions.md under the new tasks' ids; `prompt.decision_lines` puts them first in those runs.
- Feedback format (ADR 0051): `feedback_format` in project.md (`automatic`/`text_only`) picks the "Asking for feedback" rules in
  `rules.md.j2`. `prompt.MEDIA_DIR` is where visuals for a question go (`/media`); None would make agents ask in text whatever the setting.
- Files from a run (ADR 0056): agents save them in `/media` and list them in the report; `runner/media.py` copies the listed ones to
  `.surplus/runs/media/r<id>/`, and `/api/runs/{id}/media/{name}` serves them. Treat them as hostile: never follow links, never serve HTML/SVG
  without their CSP, show HTML only in an `<iframe sandbox="allow-scripts">`, and keep `frame-src 'self'` on the dashboard page.
  The dashboard shows them only through `MediaList` (`components/Media.tsx`), in the Inbox, Review and run pages.
  Cleanup (ADR 0058, `cleanup.py`): deleted 90 days after a finished run's last change (`run.updated_at`), never while a question is open.
- Run clones (ADR 0062): deleted when a run ends and its branch is in the project (`_Live.saved`); those of failed and cancelled runs after 7 days
  (their installed packages in the next daily cleanup, `cleanup.delete_packages`).
- Checker (ADR 0064, `RunService._check`, opt-in per project with `check_runs`): a second agent tries finished work while the run is `verifying`.
  `report.judge` sets the verdict, never the checker. `_Live.checking` lets `stop` reach it: without that, no hard stop would. Its commits are fetched
  only after it finished properly and the tests did not get worse. The prompt must not contain the first agent's report.
- Merging by itself (ADR 0067, opt-in per project with `auto_merge`): `runner/auto_merge.why_not` (pure) decides, asked inside `RunService.merge`'s
  lock. Never loosen "the branch did not move": it is what makes the merged code the tested code. `RunService.undo_merge` needs `run.merge_sha`;
  the resolution is then `undone` and the task a proposal. `_drive` publishes `run.reported` after this, so messages say how it ended.
- Ideas (ADR 0068): `prompt.MAX_SUGGESTIONS` new proposals per run, except for the parts of a split task; `backlog.same_work` finds near-equal titles.
- Task order (ADR 0069): `projects/order.py` (pure) asks and checks, `assist.ask` runs the CLI without tools; stored only through `ProjectService.add_links`.
- One plan at a time: `PlanService.current` can take a second; callers that waited share a plan that began after they asked. Never call it
  on the event loop. `Collector.user_observations` is reused until `store.observation_version` changes: readings and usage events are only ever
  added, so anything that edits or deletes them must also clear it. In `chat_turn` nothing may await after the busy check.
- Threads: `EventBus.publish` may be called from any thread; asyncio events and queues may not (`loop.call_soon_threadsafe`). `ProjectWatcher`
  scans all projects after each (re)start, because changes during the switch are never reported.
- Stopping: `cli.serve` publishes `events.STOPPING`, which ends the pages' live streams; a new endless stream must end on it too.
- Prompt templates (T-171): `runner/prompt.py` reads `prompts/*.j2` once at import, so a merge into this repo cannot break a running
  server; a template change needs a restart.
- Videos in tasks (ADR 0052): `prompt.names_video` looks for a video file name in the task's title, acceptance and notes; only then, or
  when a reference file of the run is a video, `video.md.j2` explains taking frames with ffmpeg.
- Reference files (ADR 0057): `projects/references.py`, API in `api/references.py`. The folder `.surplus/references/[T-012/]` is the only
  authority (notes: hidden `.<name>.note`); never add an index. `surplus/files.py` holds the
  no-links opening and content checks shared with `runner/media.py`. Edit the backlog only through `ProjectService`: it sets
  `Backlog.used_number`, so a new task never inherits a deleted task's files.
  Runs get them (ADR 0059): the folder is mounted read-only at `/references` when there are files for the run, and
  `prompt.references_for` picks what every run's prompt lists (also continued and merge runs, which do not use `run.md.j2`).
  Dashboard: `components/References.tsx` and `FileDrop.tsx` (one at a time: it listens to the whole page for pastes). Uploads go through the
  app-wide queue in `lib/uploads.ts`. The picker asks for exact types, never `image/*`, so that an iPhone sends JPEG instead of HEIC.
- Restart note (ADR 0053): `surplus/source.py` hashes the package's `*.py`/`*.j2` and `uv.lock` at startup; `/api/status` compares
  (`restart`) and the Dashboard page shows it. Any new kind of file that is read once at startup belongs in `LOADED`.
- Own restart (ADR 0061, `surplus/restart.py`): once the *committed* code differs, `RunService.new_code` blocks every new run, and the service
  restarts itself when `RunService.busy` and the chat are idle, once per code version. New work that a restart would cut off belongs in `busy`.
  First `python -m surplus.startcheck` tries the new code in its own process; older servers call it, so never rename it.
- Build note (ADR 0056): `make build` writes `static/built-from.json` (`frontend/build/builtFrom.ts`: the files the pages were really made
  from, with hashes); `BuiltPages` in `surplus/source.py` compares it for `rebuild` in `/api/status`.
- Data export (ADR 0042): `surplus/export.py`, used by `surplus export` and `GET /api/export`. Its Pydantic row models are the
  allow-list; never add a field that can hold tokens, prompts or free text.
- Insights page (ADR 0046): `surplus/insights.py` (pure) groups runs by project and local calendar week. Continued runs and
  `mode="merge"` runs count as "helper": their spend counts, their outcome does not. Spend is pp of the 5-hour window.
  Weekly utilisation (ADR 0050): `surplus/utilisation.py` (pure) uses the weekly limit's own windows, not calendar weeks;
  only readings that carry that week's reset count, and missing weeks stay empty.
- Surplus is registered as its own Surplus project (`.surplus/` is excluded locally, never committed). Agent runs
  on it get Opus/high effort and may change any code, but never a weaker sandbox (ADR 0008). Review merges of
  `backend/surplus/runner/` and `backend/surplus/chat/` with care: merged code runs on the host.

- Spend and split (ADR 0045, `predictor/spend.py`, pure): a run's spend = the trusted 5-hour fit on its own tokens, else its
  price-weighted share of the reading's rise. The manual/agent split uses the weekly fit only if both fits are trusted.
- Hourly calendar (ADR 0048, opt-in): `CALENDAR_ICS_URL` (`surplus calendar url`) gives v2 a busy/free feature. `collector/sources/ics.py`
  keeps only times; `collector/calendar_feed.py` has its own loop, in memory. The backtest scores `v2_calendar` next to `v2`, and
  the live v2 uses the calendar only if that same calendar (fingerprint in `calendar_scored`) scored better. Never log the URL.
- Reset message (ADR 0040): after a reset with no reported reset time, the dispatcher's loop has the collector send one
  Haiku message (`collector/sources/message.py`), at most hourly, also when automatic runs are off or
  paused (T-106); only the switch (`surplus reset-message off`), a limit at 100% or an API-key login holds it back. Never save its session: it would look like the user and trip the kill switch.

## Commands
- `make install` · `make check` (ruff, ruff format, mypy --strict, tsc --strict, pytest, vitest) · `make e2e`
- `make test-backend` runs pytest in parallel (xdist, one worker per usable CPU, max 8), so tests must not share ports, files or
  order. `uv run pytest` runs them one by one; `make redteam` always does.
- `make changelog` joins `docs/changelog.d/` into `docs/changelog.md` (`tools/changelog.py`); only on `main`.
- `make runner-image` · `make redteam` (real Podman, no quota) · `make redteam-agent` (real Haiku agent: spends quota;
  only run it deliberately). Tests marked `podman`/`quota` are excluded from `make check`.
- `make build` regenerates `openapi.json` + `frontend/src/api/schema.d.ts` and builds the SPA into `backend/surplus/static`.
- `uv run surplus serve|ingest|probe|status|doctor|statusline|simulate|simulate-cost-fit|pause|resume|hours|days-off|auto|while-active|reset-message|parallel|target|forecast|forecast-model|install|uninstall|link|app|telegram|ntfy|email|calendar|phone|runs|export …`
  (`surplus app` = the dashboard in its own window, ADR 0020).
- `uv` lives in `~/.local/bin` (the Makefile adds it to PATH).

## Engineering standards (plan §13)
- **Typed everywhere:** `mypy --strict`, `tsc --strict`; Pydantic models at every boundary.
- **Pure core, thin shell:** predictor, budget, planner, reset-watcher scheduling, split and the state machine are pure
  functions with no I/O. I/O lives in adapters (`collector/sources/`, `collector/store.py`, `api/`).
- **Fake time:** every time-dependent component takes a `Clock` (`surplus.clock`); tests use `FakeClock`.
- **No real quota in tests or CI:** use `backend/tests/fixtures/fake_claude.py` (FakeClaude) and recorded fixtures.
- **Internal currency is % of a limit (0–100), never tokens.** Normalise units only in `collector/limits.py`.
- **Reset times are only ever read from Claude** — never computed from scratch, hard-coded, or typed in by the user.
  Projections are `last reported reset + k × period` (`reset_watcher.project_reset`).
- Structured JSON logging (`structlog`); log every decision with its inputs.
- Every schema change gets a new Alembic migration in `backend/surplus/db/alembic/versions/`; never edit an applied one.
  Migrations use plain `sa.*` types, not model types.
- Conventional commits; small commits per phase step.
- Never read, copy, log or send subscription tokens; only the official CLI uses them (plan §9.4, `docs/compliance.md`).

## Facts learned on real machines (see `docs/spikes/`)
- Log dedup key is the global `message.id` (ADR 0001); one response = several identical-usage lines.
- Primary percent/reset source: the zero-quota `get_usage` control request (ADR 0002). It is marked experimental:
  keep `test_limits.py` contract tests green against recorded fixtures.
- `rate_limit_event` utilisation is a 0–1 fraction; probe and status line use 0–100.
- The repo may be on an NTFS (`fuseblk`) mount: `chmod` is a no-op there and `sed -i` prints a harmless
  "preserving permissions" warning. Secrets and the API token live in `~/.config/surplus/` (0600; keep it on a Linux file system).
- Ubuntu 24.04 blocks unprivileged user namespaces for `bwrap` (AppArmor) → see ADR 0003.
- Never `pkill -f`/`pgrep -f` a pattern that also appears in your own command line: it kills the shell running it.
  Stop background servers by PID file.
- In containers the setup token cannot read limits via `get_usage`; use the stream's `rate_limit_event`.
  The host probe stays primary. Only `CLAUDE_CODE_OAUTH_TOKEN` is passed (as `podman run -e NAME`, value from
  the child process env, never on a command line); other secrets in `secrets.env` never reach a container.
- Runner trust boundary (ADR 0006): never run host git inside a run clone after the agent touched it; use the
  container. Run containers carry an instance label; only touch containers of your own instance.
- Rootless Podman: `--tmpfs /home/agent:U` gives the keep-id user a writable home; `podman logs --since` needs
  RFC 3339 with a colon in the offset.
- The runner image has `ffmpeg`/`ffprobe` (ADR 0051); Claude cannot open video, only frames taken from it. A change in
  `runner-image/` reaches users only after `surplus runner build`: say so in the changelog.
  The build labels the image with the Containerfile's hash and `surplus doctor` compares it (ADR 0052, `runner/image.py`).
- TypeScript is pinned to 5.x because `openapi-typescript` needs the JS compiler API (TS 7 has none).
