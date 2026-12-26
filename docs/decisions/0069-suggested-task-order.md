# 0069 — Claude suggests which tasks wait for which

- Status: accepted · Date: 2026-12-26 · Extends ADR 0060

## Context
Tasks can wait for others (ADR 0060), but only new features get those links by themselves (ADR 0065). In an older backlog, "after 2/5" often
stands only in the text.

## Decision
- A button in the Backlog tab sends the open tasks to Claude (Sonnet, one turn, no tools) and shows the answer as one list with a short reason per link.
  Nothing is stored until the user agrees; what they untick is left out.
- The server keeps only links it can store: known open tasks, no circles, and no accepted task that waits for a proposal. Storing is all or nothing.
- Tasks that look the same are only pointed out. Surplus never deletes one.
- The To do list marks the task that an automatic run would take next, from the same `select_task` that picks it, and says when finished work
  that waits for the user holds the project up.

## Not chosen
- Doing this by itself after every change: it costs usage, and a wrong link makes work wait.
