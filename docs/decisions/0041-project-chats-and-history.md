# 0041 — Chats about a project, and a short history

- Status: accepted · Date: 2026-12-23 · Extends ADR 0023, 0035 and 0039 · Decision 4 replaced by ADR 0049 · Amended by ADR 0050

## Context
The user wants to ask the chat how a project is going, to have a small chat history, and the chat not to open at once. Until now the
chat got one line per project (name, status, number of open tasks), knew nothing about runs, kept one conversation, and came back open
after every reload.

## Options
How the chat learns about progress:
1. **Surplus writes a progress picture into the `<surplus_state>` block.** Same tools, same readable folders.
2. Let the chat find out by reading `.surplus/`. Slow, and run states (merged, waiting for review, discarded) are only in the database.
3. Also let it read the project's source code. Better answers about code, but it widens what a chat session may read.

Where the history lives:
1. **In the browser**, where the one conversation already was.
2. In the database: shared between PC and phone, but it needs a table, an API, and a rule for how long answers are kept.

## Decision
Option 1 for both: the smaller step, with no new permissions.

1. `chat/progress.py` (pure) words the project's goals, tasks, runs with their reports, reviews and open questions. All lists and texts are
   bounded. The project comes from the chat's own selector (`project` in `POST /api/chat`); `null` means the project of the page and an
   empty string means no project.
2. The wording keeps "an agent finished it" apart from "it is merged", and tests Surplus measured apart from the agent's claims. The system
   prompt forbids made-up percentages, because Surplus does not track how complete a goal is.
3. Reports and titles are text that agents wrote. They cannot close the `<surplus_state>` block, and a misled answer can still only draft.
4. The browser keeps the last 15 conversations, one storage key each, so two tabs do not overwrite each other. Each one resumes its own
   CLI session. When storage is full the oldest go first.
5. The panel opens only on the user's action. It shows the running answer or the last conversation; on another project's page it starts a
   new one, so "how far is it?" is not answered about the wrong project.
6. Links in answers: app pages open in the app, websites in a new tab, everything else is plain text.

## Consequences
- The CLI flags and the folders the chat can read are unchanged.
- A question about a project sends more text, up to about 10 runs and 30 lines of tasks and goals.
- The phone and the PC each have their own history. Clearing the browser's data clears it; the CLI's session files stay.
- The CLI deletes old session files (after 30 days by default) and looks them up by folder, so a kept conversation can lose its
  session (T-113). The server therefore keeps the chat's stored messages (ADR 0049) ready with every follow-up question.
  They are used only when the CLI says that the session does not exist, which costs no quota: the same turn then asks the
  question once more in a new session, with those messages as an `<earlier_messages>` block (`render_earlier`: the newest 40,000
  characters, 8,000 per message). A `notice` event tells the user, and is stored with the answer (migration 0012). Any other
  failure is never retried. Flags and folders stay the same.
- Conversations from before this change keep their old system prompt, but they do get the new progress lines.
- The panel says when, and why, the chosen project's source code cannot be read (T-109, `chat/source.py`). It checks the project
  folder against the folders the CLI is really given, which since ADR 0050 include the source code of the project the question is about.
