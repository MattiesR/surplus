# 0051 — How agents ask for feedback: text, or a visual when it helps

- Status: accepted · Date: 2026-12-25 · Visuals switched on 2026-12-26 (T-162)

## Context
Agents ask in words only. A choice about look, motion or a large design is easier to make with a mockup, an animation or a
short presentation. T-138 adds the guide for that, "after the dashboard shows run media". That feature is not in the code
yet: a file an agent makes has no agreed folder, no page shows it, and the wrap-up commits every file left in the clone.

## Decision
1. **The run rules have a short guide** (`rules.md.j2`, "Asking for feedback"): text for small or easily reversed choices, 2-3
   mockups for look and layout, an HTML animation or short recording for motion, an HTML slide deck for a large or
   hard-to-reverse decision. The cheapest format that makes the choice clear wins.
2. **Ask first for large decisions.** If the task and earlier decisions leave one open, the agent asks before it implements
   and makes no commits. This holds in every setting, also when the question is text.
3. **Every question must make sense as text,** because Telegram and e-mail show only that.
4. **A project setting,** `feedback_format` in `project.md` (`automatic` or `text_only`, default `automatic`).
5. **No visuals until they can be seen.** While `prompt.MEDIA_DIR` is None, `automatic` also asks for text. Otherwise
   agents would spend quota on files nobody sees, and the wrap-up would commit them to the user's branch.

## Switched on (T-162, 2026-12-26)
The files are outside the clone, so the wrap-up never commits them, and the listed ones are kept after the run (ADR 0056). The
dashboard shows them with their question (T-137). So `MEDIA_DIR` is now `container.MEDIA` (`/media`), and the rules tell agents to list each
file in the `media` of its question. Set it back to None to switch visuals off for all projects.

## Consequences
- The guide adds about 20 lines to the rules of every run.
- A run that makes visuals spends some of its budget on them. `text_only` avoids that for a project.
