# Surplus beta: a guide for testers

Thank you for testing Surplus. This guide takes you from a fresh copy to a first reviewed run, and shows how to stop Surplus
and remove it. Read [Before you start](#before-you-start) first: it covers your subscription and one security risk
that you should accept knowingly.

- [What Surplus does](#what-surplus-does)
- [Before you start](#before-you-start): the terms, the costs, the token risk
- [Requirements](#requirements)
- [Setup](#setup)
- [Your first run](#your-first-run)
- [Automatic runs](#automatic-runs)
- [Pause and stop](#pause-and-stop)
- [Uninstall](#uninstall)
- [Known limits](#known-limits)
- [When something goes wrong](#when-something-goes-wrong)

## What Surplus does

A Claude subscription has a 5-hour limit and a weekly limit, and part of both often goes unused. Surplus runs on your own computer.
It reads how much you have used, forecasts how much you will still need, and lets Claude Code agents work on your own
projects with what is left.

- Each run works on one task from a project's backlog, in a container, on a git branch of its own.
- Agents never merge or push. You read the result, then merge or discard it.
- Automatic runs are off until you turn them on. Until then, a run starts only when you press *Run*.

## Before you start

### Your subscription and its terms

**You use your own Claude subscription, under your own agreement with Anthropic. Check that its terms allow this use before you
start.** Surplus is not made or approved by Anthropic, and the maker of Surplus has not yet had this use confirmed.

Two passages to read, as they stood on 25 December 2026:

- The [consumer terms](https://www.anthropic.com/legal/consumer-terms) forbid access "through automated or non-human means, whether
  through a bot, script, or otherwise", except with an API key "or where we otherwise explicitly permit it".
- The [Claude Code legal page](https://code.claude.com/docs/en/legal-and-compliance) says that the advertised limits "assume
  ordinary, individual usage of Claude Code and the Agent SDK", and it restricts what other developers may do with
  subscription logins.

Surplus works only through the official Claude Code program, but that does not settle the question. Anthropic decides what it
allows, and it can act against an account that breaks its terms. If you are unsure, ask Anthropic or do not take part. Do not use a
subscription that belongs to your employer or to someone else without their permission.

### What it costs

Surplus itself is free to test. It uses the limits of your subscription, and these parts use them:

| What | When |
|---|---|
| Agent runs | When you press *Run*, or by themselves after you turn on automatic runs |
| The *Ask* chat | When you ask something |
| *Help me write acceptance criteria* in the project wizard | When you press it (one small Haiku call) |
| A short Haiku message to learn the next reset time | **By itself, on by default**: at most once an hour, only when Claude reports no reset time after a reset |

The last one also starts a new 5-hour window, and it is sent even when automatic runs are off or paused. To turn it off, run
`uv run surplus reset-message off`. Reading your limits costs nothing.

- **You can run short.** Agents use the same limits as you do. A run stops by itself at 85% of the 5-hour limit or 90% of the weekly
  limit, unless you change that. The forecast can still be wrong, and then you may have to wait for a reset.
- **You can pay extra.** If usage credits are turned on in your Claude account, use above your limits costs money. To rule that out,
  turn them off on claude.ai under *Settings > Usage*.

### The token risk

Agents need a login of their own. You make a token with `claude setup-token`, and Surplus keeps it in
`~/.config/surplus/secrets.env`, which only your user can read. The token is valid for one year and works on your
subscription.

**An agent that is tricked could leak this token.** Claude Code hides it from the commands an agent runs, but a program in the same
container can still read it from the memory of the Claude process. Text that an agent reads, such as a web page or the README of a
package, can contain instructions meant to trick it (*prompt injection*). By default an agent can reach the whole public internet, so
it could send the token away. Whoever has the token can use up your limits until you revoke it.

What already protects you: the container cannot reach your home folder, your other files or your local network, and the token is
never on a command line or in a log.

What you can do:

- **Limit where agents can connect**, in step 6 of the setup. This is the strongest protection, but runs that need other hosts then fail.
- **Use projects you trust.** An agent gets the project's whole git history, so do not use a project with passwords or keys in it.
- **Revoke the token** when a run looks suspicious, and when you stop testing. See [Revoke the token](#revoke-the-token).

The full reasoning is in [ADR 0007](decisions/0007-token-exposure-and-egress-allowlist.md).

### Merged code runs on your computer

The container protects you only while the agent works. After you merge, its code is part of your project and runs with
your own rights. Read the changes before you merge, above all in scripts, build files and dependencies.

## Requirements

- **Linux with systemd.** Surplus is developed on Ubuntu 24.04 and has not been tested on other systems. macOS and Windows do not work.
- **A Claude Pro or Max subscription**, and [Claude Code](https://code.claude.com/docs/en/setup) signed in to it. Use `claude` at
  least once before the setup. An API key is not enough: Surplus needs the limits of a subscription.
- **[Podman](https://podman.io/docs/installation)**, used without root. On Ubuntu: `sudo apt install podman`.
- **[uv](https://docs.astral.sh/uv/getting-started/installation/)**, which also gets the right Python (3.12 or newer).
- **[Node.js 22](https://nodejs.org/en/download)** with npm, to build the dashboard.
- **git** and **make**.
- **Memory:** a run may use up to 4 GB and 2 CPU cores.
- Optional: Chrome, Chromium, Brave, Edge or Vivaldi, to show the dashboard in its own window.

## Setup

Put the copy of Surplus that you were given in a folder where it can stay: the background service runs from there. **Run every
`make` and `uv run surplus` command in this guide from that folder.** Where the dashboard or a message says `surplus …`, type
`uv run surplus …`.

1. Install the packages and build the dashboard:

   ```bash
   make install
   make build
   ```

2. Build the container image for the agents. This downloads Debian, Node.js and Python, but uses nothing of your subscription:

   ```bash
   make runner-image
   ```

3. Make the token for the agents. The command opens your browser, then prints the token:

   ```bash
   claude setup-token
   ```

4. Store the token. These commands make a file that only you can read, and open it in an editor:

   ```bash
   mkdir -p ~/.config/surplus
   touch ~/.config/surplus/secrets.env
   chmod 600 ~/.config/surplus/secrets.env
   nano ~/.config/surplus/secrets.env
   ```

   Add this line with your own token, then save. Do not paste the token anywhere else.

   ```text
   CLAUDE_CODE_OAUTH_TOKEN=your-token
   ```

5. Check the setup:

   ```bash
   uv run surplus doctor
   ```

   `claude CLI`, `auth + limits probe`, `podman (rootless)`, `agent runner` and `log dir` should say `ok`. Warnings about
   `percent source fresh`, `notification channels` and `service` are normal now.

6. Start Surplus. It then runs in the background, starts when you log in, and is in your app menu. Choose one:

   ```bash
   # agents can reach the whole public internet
   uv run surplus install
   ```

   ```bash
   # agents can reach only these hosts (safer for your token)
   SURPLUS_EGRESS_ALLOW="api.anthropic.com,pypi.org,files.pythonhosted.org,registry.npmjs.org" uv run surplus install
   ```

   Keep `api.anthropic.com` in the list, and add the hosts your projects need. To change the list later, run the command again with
   the new list. Running it without a list removes the limit.

7. Open the dashboard:

   ```bash
   uv run surplus app
   ```

   To use a normal browser tab instead, open the link that `uv run surplus link` prints. The link signs you in, so do not share it.

The dashboard shows your limits after a moment. Only your own computer can reach it.

## Your first run

Choose a small project that you know well and that has tests.

1. Go to *Projects > New project*. Fill in the name, a short description and a goal. For an existing project, choose
   *Existing folder* and enter its full path.
2. Fill in the *Test command*, for example `npm ci && npm test`. Surplus runs it in the container after each run, in a fresh copy
   of your project, so it should also install what the tests need. Without a test command you have no test result, and Surplus does not tick off finished tasks.
3. Press *Create project*. The settings are plain text files in the `.surplus` folder of your project.
4. On the *Backlog* tab, add one small task. Say in *Acceptance* how you will know that it is done.
   If a screenshot says it better, add it with *Files* next to the task.
5. Press *Run* next to the task. Surplus first checks everything and lists what is in the way. Agents see only committed work, so
   commit your own changes first.
6. Press *Start run on T-001*. The page shows what the agent does. *Stop and report* ends the run early and keeps its work.
   *Cancel* throws the work away.
7. When the run says *needs review*, read its report, its test result and the diff. Then choose:
   - *Merge branch* puts the work in your project. Nothing is pushed.
   - *Discard* deletes the branch.

That was your first reviewed run. The run page also shows its *spend*: how many percentage points of the 5-hour limit it used.
Do a few runs by hand before you turn on automatic runs, so you know what they cost you.

You can also review in the terminal:

```bash
uv run surplus runs list --waiting
uv run surplus runs show 1 --diff
uv run surplus runs merge 1
uv run surplus runs discard 1
```

## Automatic runs

Surplus can start runs by itself when it expects you to have room left. Every run still waits for your review.

```bash
uv run surplus hours "mon-fri 09:00-18:00"   # your usual working hours, for the forecast
uv run surplus quiet "mon-sun 22:00-24:00"   # optional: no automatic runs at these times
uv run surplus auto on
uv run surplus auto off
```

- While you use Claude, no new automatic run starts. **A run that is already going continues** until it is done or reaches its limit.
- Start with the defaults. A higher `uv run surplus target` or a less careful `uv run surplus forecast` uses more of your week, and makes it
  more likely that you run short.

## Pause and stop

| You want to | Do this |
|---|---|
| Stop one run | *Stop and report* on its page |
| Stop all runs for a while | *Pause 4 h* on the dashboard, or `uv run surplus pause 4h` |
| Stop all runs until you say so | *Pause until I resume*, or `uv run surplus pause until-resume` |
| Go on | *Resume*, or `uv run surplus resume` |
| Stop only the automatic runs from starting | `uv run surplus auto off` |
| Stop the whole program until your next login | `systemctl --user stop surplus` |
| Start the program again | `systemctl --user start surplus` |

After a pause, running agents stop within a few minutes. Surplus still runs the tests, and keeps the work for your review. A pause does
not stop the short reset message: use `uv run surplus reset-message off` for that. Stopping the whole program stops everything, and it interrupts a run that is
still going. So pause first and wait until no run is active.

Pause Surplus before a deadline or a busy day. The forecast does not know about them.

## Uninstall

1. Merge or discard the runs that wait for you, then stop all runs and wait until none is active:

   ```bash
   uv run surplus pause until-resume
   ```

2. If you turned on phone access, turn it off:

   ```bash
   uv run surplus phone off
   ```

3. Remove the background service and the app menu entry. Your data stays:

   ```bash
   uv run surplus uninstall
   ```

   To come back later, stop here. After a new `uv run surplus install`, end the pause with `uv run surplus resume`.

4. Remove the container parts:

   ```bash
   podman rm --force surplus-egress
   podman network rm surplus-agents
   podman rmi localhost/surplus-runner:latest
   ```

5. [Revoke the token](#revoke-the-token).

6. Delete Surplus's data and settings. This cannot be undone. It removes your usage history, the run logs and the stored token:

   ```bash
   rm -r ~/.local/share/surplus ~/.config/surplus
   ```

7. Delete the folder with your copy of Surplus.

Your projects stay as they are, also those in `~/surplus-projects`. In each project you can delete the `.surplus` folder, and any
leftover branches whose names start with `surplus/`. If you ever ran `uv run surplus statusline install --apply`, also remove the `statusLine` entry from
`~/.claude/settings.json`.

### Revoke the token

Deleting the file does not make the token invalid. Making a new token may not do so either. Claude Code has no command for it,
so do it on claude.ai:

1. Go to *Settings > Claude Code* and remove the token under *Authorization tokens*.
2. If you cannot tell which one it is, or you think it leaked, use the option to log out of all devices in your account settings.
   You then have to sign in everywhere again.

These pages belong to Anthropic and can change. If you cannot find them, ask Anthropic's support. To keep using Surplus, make a new token and
replace the line in `secrets.env` (steps 3 and 4 of the setup).

## Known limits

- **This is a beta.** You can meet bugs, and things can change between versions. Keep a backup of your projects, for example by
  pushing them to a git server.
- **Updating is not covered yet.** Ask the person who gave you Surplus before you install a newer version over this one.
- **It starts carefully.** Surplus learns from your use, and its forecast becomes fully confident only after about four weeks. Until then
  it leaves more room unused.
- **It sees only part of your use.** It reads the Claude Code logs of this computer. Use on claude.ai or on another computer shows up only as a higher percentage.
- **It depends on an experimental part of Claude Code** to read your limits. An update of Claude Code can break that. Without fresh
  limits, no new run starts.
- **It works only while your computer is on** and you are logged in.
- **Agents cannot install system packages**, and they have no access to your local network, your other projects or private servers.
- **Runs are limited** to 45 minutes and 40 turns, unless you change that in the project's settings. Large tasks may need several runs.
- **Disk use grows.** Every run keeps its log and a backup of the project's git history in `~/.local/share/surplus/runs`.

## When something goes wrong

| Problem | Try this |
|---|---|
| Something does not work | `uv run surplus doctor` says what is missing |
| The dashboard does not open | `journalctl --user -u surplus -n 50` shows the last messages of the service |
| "Something already listens on" the port | Stop the `uv run surplus serve` that you started yourself, then install again |
| "no fresh reset times from Claude" | Run `uv run surplus probe`. If it fails, check that `claude` still works and is signed in |
| "the repository has no commits yet" | Make a first commit in your project |
| A run fails because it cannot reach a host | Add the host to the list of step 6 of the setup |
| A project was paused after 3 failed runs | Look at the runs, then set the project to active in its settings |

Send your feedback to the person who gave you Surplus: what you did, what you expected and what happened. Surplus sends nothing to its
maker by itself. Never send `secrets.env` or a sign-in link, and check logs, reports and screenshots for private details before you
share them. `uv run surplus export` writes your limit readings and runs without prompts, task titles or secrets, which can help with
questions about the forecast. It does contain your usage times.
