# 0051 — How agents ask for feedback: text, or a visual when it helps

- Status: accepted · Date: 2026-12-25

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
5. **No visuals until they can be seen.** `prompt.MEDIA_DIR` is None, and then `automatic` also asks for text. Otherwise
   agents would spend quota on files nobody sees, and the wrap-up would commit them to the user's branch.

## To switch visuals on
Set `MEDIA_DIR` to the folder the dashboard shows, once files in it are kept after the run and are not committed by the wrap-up
(a run that only asks must stay without commits). Then drop the last sentence of the hint in the settings form.

## Consequences
- Until then the two settings differ only in the reason the agent reads for asking in text.
- The guide adds about 20 lines to the rules of every run.
