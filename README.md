# Surplus

Put the unused part of your Claude subscription to work.

A Claude subscription has a 5-hour limit and a weekly limit, and most weeks a good share of both goes unused.
Surplus watches your usage, predicts how much you will still need before the next reset, and lets Claude Code
agents work through your project backlogs with what is left. You stay first: agents keep out of the room you are expected to
need, and every change waits for your review.

Testing the beta? Start with the [guide for testers](docs/beta.md).

## What it does

- **Tracks usage.** It reads the percentages and reset times straight from Claude and adds the Claude Code
  logs on this machine. It splits your weekly use into you, chat and other apps, and agents.
- **Plans.** It learns your weekly rhythm and forecasts your own use until the weekly reset. It plans agent
  work only in the room that is left, and saves most of that for the end of the week.
- **Runs agents safely.**
  - Each run works on one task from a project's `backlog.md`.
  - Runs happen in a rootless Podman container with no access to your LAN, on a branch of their own, with a
    hard stop in % of the limit.
  - Agents never push or merge: you review the diff and merge or discard.
- **Works from your examples.** Add screenshots, PDFs, videos and text files to a project or to one task, from the PC or your
  phone, with a note on what each one is for. Agents can read them, so add nothing secret.
- **Asks you.** Agents can ask questions. You answer them in the Inbox, and the answers go to the project's
  `decisions.md`.
- **Explains itself.** The Ask panel is a read-only Claude chat about how Surplus works, what it is doing now and
  how far each of your projects is. It can read the source code of the project you ask about, but not its secret files. It keeps your last chats, the same on every device. Ask it for a change and it drafts backlog tasks for the agents; it can also draft a project's
  description and goals. Nothing is saved until you click.
- **Gives you control.**
  - Automatic runs are off until you run `surplus auto on`.
  - `surplus pause 4h` and the Pause button stop all runs.
  - While you use Claude, no new automatic run starts, unless you turn on `surplus while-active on`. A run that is already
    going keeps to its hard stops.
  - After a reset that leaves the new reset time unknown, Surplus sends one short Haiku message to learn it, also when
    automatic runs are off or paused. It costs a little quota and starts the 5-hour window. `surplus reset-message off`
    stops that.
  - `surplus parallel 2` lets two runs work at once. They share one budget.
  - `surplus forecast balanced` plans for a typical busy week instead of your busiest one. This fills more
    of the week, but a week with a late deadline can run short: pause Surplus before a deadline.
- **Knows your days off.** For the optional v2 forecast you can list days off, past ones too, on the dashboard or with
  `surplus days-off 2026-12-24 2026-12-31`. It can also fetch busy times from your calendar only when you ask: store
  its private ICS link with `surplus calendar url --on-demand`, then press *Refresh calendar*. Surplus keeps only the times,
  and this calendar never lowers its P90 forecast. `surplus calendar off` removes the link and the times.
- **Reaches your phone.** An optional Telegram bot sends run reports, questions and alerts. From the phone you
  can rate a run 👍/👎, merge or discard it (with a confirmation), answer questions, accept proposed tasks, and
  `/pause 3h`. It can send a daily digest (`/digest 08:00`). Create a bot with @BotFather, then run `surplus telegram token` and `surplus telegram pair`.
  `surplus telegram test` sends one test message, or says why it cannot.
- **The full dashboard on your phone, privately.** With [Tailscale](https://tailscale.com) on this PC and your phone,
  `surplus phone on` prints a QR code that signs your phone in. Only your own devices can reach it;
  `surplus phone off` ends it at once.
  Install it as an app from the browser menu, and turn on notifications under *App and notifications* on the Settings page.
- **Review in minutes.** The Review page shows finished work per project. Merge or discard it, tick the suggestions
  you like, and type or speak what should change.
  If newer work is in the way of a merge, Claude combines the two and the tests decide.
- **Shows what it was worth.** The Insights page lists, per project and week, the runs, their spend, how many you merged or
  discarded, and the spend per merged run. It also shows how full each past week of the weekly limit got, and how much of
  that was you or the agents.
- **Pushes alerts, if you want.** Optional [ntfy](https://ntfy.sh) pushes carry run reports, questions and
  alerts (a paused project, a failed run, stale limit readings, idle agents waiting for you). They are one-way:
  you act in the dashboard, Telegram or `surplus runs`. Run `surplus ntfy url` and paste a topic URL such as
  `https://ntfy.sh/<long random topic>`, then `surplus ntfy test`. Anyone who knows the topic can read the
  pushes, so pick a long random one or self-host. Surplus keeps the URL in `secrets.env` and never logs it.
  `surplus ntfy off` stops the pushes.
- **Sends a daily e-mail, if you want.** It says what the agents did, how full the week is and what waits for you. Run
  `surplus email setup` (with Gmail, use an app password), then `surplus email test` and `surplus email digest 08:00`.
  It contains no project names, and replies are not read. Surplus keeps the password in `secrets.env` and never logs
  it. `surplus email off` stops the e-mails and removes the login.
- **Knows when you are in meetings, if you want.** Run `surplus calendar url` and paste your calendar's private ICS link
  (Google Calendar: *Settings → your calendar → Secret address in iCal format*), then `surplus calendar test`. Surplus reads
  the calendar every hour, never changes it, and keeps only the times you are busy. The v2 forecast uses them only while the backtest shows that it
  helps. The link stays in `secrets.env` and is never logged. `surplus calendar off` removes it.
  To have it fetched only when you ask, use `--on-demand` instead (see *Knows your days off* above).

## Requirements

- Linux with systemd, Python 3.12 and [uv](https://docs.astral.sh/uv/), and Node 22 (to build the dashboard).
- Rootless Podman, for agent runs.
- Claude Code (`claude`), signed in to a Pro or Max subscription.

## Quick start

```bash
make install            # backend and frontend dependencies
make build              # build the dashboard
make runner-image       # the agent container image
uv run surplus doctor   # check the CLI, the limits probe, Podman and the logs
uv run surplus install  # run in the background at login, and add "Surplus" to the app menu
uv run surplus app      # open the dashboard in its own window
```

After an update of Surplus that changes `runner-image/`, run `uv run surplus runner build` once: agents keep using the old
image until then. `uv run surplus doctor` warns when the image is out of date, and the changelog says what changed, most recently
ffmpeg (video frames and short recordings).

Useful commands:

| Command | What it does |
|---|---|
| `surplus status` | Current usage and reset times |
| `surplus hours "mon-fri 09:00-18:00"` | Your usual working hours, a starting point until Surplus has history |
| `surplus auto on\|off` | Turn automatic agent runs on or off |
| `surplus target 100` | How full the week may end (default 90; above 90 only in the last 48 h, or from up to 96 h before the reset when quiet hours close most of those) |
| `surplus pause 4h` / `surplus resume` | Pause and resume all agent runs |
| `surplus export my-folder` | Write your limit readings, the hourly usage split and your runs as CSV (`--format json` for JSON) |
| `surplus link` | Print a sign-in link for a normal browser tab |
| `surplus uninstall` | Remove the service and the launcher; your data stays |

The dashboard listens on `127.0.0.1:8765` only.

### Exporting your data

`surplus export` writes three files; `/api/export` (`?format=json` for JSON) downloads the same files as a zip. Times are
UTC, and every `_pct` column is % of a limit (0-100).

- `limit_readings`: each reading of a limit, with the reset time Claude reported.
- `usage_split_hourly`: manual, agent and invisible use per hour, in % of that week's limit. Weeks in which Surplus did not
  record the weekly breakdown are left out.
- `runs`: each agent run with its model, limits, times, spend and outcome.

Token counts, prompts, reports, error texts, task titles, branch names and secrets are never in it.

## Projects

A project is a folder with a `.surplus/` directory of plain Markdown files: `project.md` (settings),
`goals.md`, `backlog.md` (tasks such as `T-001`), and `decisions.md`. You edit them in the dashboard or in
any editor.

## Development

```bash
make check   # ruff, mypy --strict, tsc --strict, pytest, vitest
make e2e     # Playwright against an isolated backend
make dev     # backend on :8765, Vite on :5173
```

Tests never use real quota: Claude is faked.

## Docs

- `docs/beta.md`: the guide for beta testers.
- `IMPLEMENTATION_PLAN.md`: the build spec.
- `docs/decisions/`: architecture decisions (ADRs).
- `docs/changelog.md`: what changed, per phase. The newest changes wait in `docs/changelog.d/` until `make changelog` joins them.
- `docs/design/themes/index.html`: a mockup of three possible themes; open it in a browser.
- `docs/compliance.md`: how subscription tokens are handled.
- `CLAUDE.md`: working notes for Claude Code.
