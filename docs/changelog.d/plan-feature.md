## Unreleased — plan a whole feature in the chat · 2026-12-26

**Added**
- The chat about a project has *Plan a whole feature*. Claude reads the project, asks everything that is open in one message, and then
  drafts all tasks in their order. Your answers are stored with the tasks, so every agent that works on them knows them.
- `POST /api/projects/{id}/backlog/tasks` takes `decided`: questions and answers that go to `decisions.md` with the new tasks.

Chats from before this change do not know how to plan: start a new one.

**Fixed**
- Creating a project sometimes failed with a server error, because the file watcher added the same project at the same moment.
