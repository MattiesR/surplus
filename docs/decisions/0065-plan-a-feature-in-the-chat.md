# 0065 — Plan a whole feature in the chat

- Status: accepted · Date: 2026-12-26 · Extends ADR 0039

## Context
A feature becomes several runs. Each agent asks its own questions at the end of its run, so the user is interrupted once per task, and
agents of one feature can choose differently. The chat already drafts tasks and their order, but not from settled answers.

## Options
1. **Teach the chat to plan, and store the answers with the tasks.** No new page, table or permission.
2. A planning run in a container that writes the tasks itself. It costs a run, and its tasks would need accepting one by one.
3. A plan page with its own form and storage. It repeats the chat and the backlog.

## Decision
Option 1.

1. The system prompt says: read first, ask everything open in one message with lettered options and a recommendation, then draft.
2. The `surplus-tasks` block may hold `Decided: question → answer` lines. The panel shows them above the tasks, and the same click
   that adds the tasks stores them.
3. They go to `decisions.md` in one entry each, with the new tasks' ids in the heading. A run's prompt lists decisions that name its
   task first, so every task of the feature gets them. At most 12, below the 15 a prompt lists.
4. Tasks are written before decisions, because the ids are only known then. When `decisions.md` keeps changing, the user gets an error
   while the tasks are already there.

## Consequences
- The chat stays read-only, and nothing is stored before the user's click.
- The quality of the questions depends on the model and on the prompt; tests cover only the format and the storage.
- A task that waits for another also waits for the user to merge it, so a long chain is slow until safe work is merged automatically.
