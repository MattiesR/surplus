# 0023 — A help chat about Surplus, read-only by construction

- Status: accepted · Date: 2026-11-28 · Amended by ADR 0049

## Context
The user asked for a Claude chat on the right of the dashboard to ask how Surplus works. It should see the
whole Surplus repository and the app's live state, and it should be able to write project descriptions and
goals, but never change Surplus's own code.

## Options
1. **The official CLI on the host, with only read tools** (`claude -p --tools Read,Glob,Grep --restricted`),
   streamed to the browser. Writes go through Surplus's own API after the user clicks Apply.
2. The same, plus `Edit`/`Write` limited by path rules to `.surplus/` folders. This depends on permission-rule
   path matching being exact, and an agent could rewrite a project's front matter (model, share cap, runner
   overrides).
3. A run container per question. It is safe, but slow (seconds to start), and it needs the setup token and
   Podman for a help feature.

## Decision
Option 1: it needs the fewest permissions and leaves every write to the user.

1. **Read-only is structural.** `--tools Read,Glob,Grep` means no Bash, Edit, Write, WebFetch, agents or MCP
   tools exist in the session. `--restricted` confines the file tools to the working directory (the Surplus
   repo) and the `--add-dir` folders (each registered project's `.surplus/`), and it ignores user, project and
   local settings files, so no allow rule or hook can widen this. `--permission-prompts none` refuses
   anything that would prompt. `--strict-mcp-config` and `--disable-slash-commands` are passed as well.
   Verified on this machine (CLI 2.1.332, Haiku): only those three tools are listed; reading `/etc/hostname`
   or a file next to an added `.surplus/` is refused. The CLI also always allows its own temp dir
   (`/tmp/claude-<uid>/`), which holds other Claude Code sessions' scratch files. They are the user's own and
   only reach the user's own chat, so this is accepted.
2. **The question goes in on stdin**, never on the command line: it cannot be read as a flag and does not
   show up in `ps`. A resumed conversation's id must be a UUID (Pydantic) before it reaches `--resume`.
3. **Live state per message.** The CLI records the system prompt on a conversation's first request and
   reuses it on resume, so the system prompt is static (role, rules, proposal format). Each question is
   prefixed with a `<surplus_state>` block: page, limits and resets, week split, control and dispatcher
   state, preferences, a plan summary and the projects with their `.surplus/` paths.
4. **Writes are proposals.** Claude writes a fenced ```` ```surplus-goals:<id> ```` or
   ```` ```surplus-description:<id> ```` block. The panel shows it with a Text / Changes (line diff) view and an
   Apply button. Goals go through the existing `PUT /api/projects/{id}/docs/goals`. A description goes
   through the new `PUT /api/projects/{id}/description`, which replaces only the prose after the front matter
   and keeps the settings byte for byte; a body that starts with front matter is refused. Both use the
   file's hash, so a file changed since the draft gives a conflict instead of being overwritten. Undo writes
   back the previous text.
5. **Quota.** It is the user's own usage. The session is persisted (named "Surplus help chat"), so the
   collector counts it as manual Claude Code use, exactly like `projects/assist.py`, and the activity detector
   sees the user as active. Model: Sonnet by default, Haiku and Opus selectable in the panel. One turn at a
   time (409 otherwise), at most 30 tool turns and 10 minutes per turn. Closing the request (Stop, closing
   the panel, leaving the page) kills the CLI.

## Consequences
- The chat can read everything in the repository, including `.surplus/` run reports that agents wrote.
  An injected instruction there could at worst produce a misleading answer or proposal, and a proposal
  still needs the user's click.
- Chat sessions appear in `claude --resume` for the repository, under the name "Surplus help chat".
- The chat needs a source checkout: Surplus finds it from its own package location (`SURPLUS_CHAT_REPO`
  overrides it). Without one, `GET /api/chat` says why and the panel shows it.
- Tests use a FakeClaude and a trimmed recording of the real stream (`tests/fixtures/chat/stream.jsonl`).
  The flags that make the session read-only are pinned in `test_chat.py`.
