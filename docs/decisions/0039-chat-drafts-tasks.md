# 0039 — The help chat lists new tasks, the user adds them

- Status: accepted · Date: 2026-12-22 · Extends ADR 0023

## Context
The user wants the chat to have write access to list new tasks, so that code can be changed from the chat indirectly:
the chat writes the task, an agent does it in the sandbox. Until now the chat could only name tasks in plain text, and
the user had to retype them in the Backlog tab.

## Options
1. **A third proposal block, added with one click.** The chat session keeps its three read tools.
2. Surplus adds the block's tasks by itself when the answer ends, as `proposed`. No click in the chat, but every one still
   needs accepting, and a misread question leaves lines in `backlog.md`.
3. The same, as open tasks. With automatic runs on, text the chat read somewhere (a run report, a file) could then become
   an agent run without the user seeing it.
4. A write tool for the chat. It breaks "read-only by construction" (ADR 0023).

## Decision
Option 1.

1. The chat writes a ```` ```surplus-tasks:<id> ```` block: `backlog.md` lines without an id. The system prompt tells it to
   do so whenever the user wants something changed, and to put everything the agent needs in the task.
2. The panel shows each task with a checkbox, and one button adds the ticked ones. They are open tasks, not proposals: the
   click is the user's acceptance.
3. `POST /api/projects/{id}/backlog/tasks` adds them in one edit, all or none. It takes no base hash: adding overwrites
   nothing, so it applies to the newest file. Surplus gives the ids.
4. A draft whose title is already in the backlog, finished tasks included, is marked with that task's id and cannot be added.
   This also covers a page that was reloaded after adding.
5. A line that is not a valid task is shown as such and not added; nothing is guessed.
6. Only adding is possible. Editing, reordering, accepting and deleting stay in the Backlog tab, which is also where an
   added task is removed again: there is no Undo in the chat, because a run may already have started on it.

## Consequences
- The CLI flags, the sandbox and what the chat can read are unchanged.
- The CLI keeps a conversation's first system prompt, so conversations from before this change do not know the block.
