## Unreleased — fewer runs that only combine conflicts · 2026-12-26

**Changed**
- When several finished runs conflict with newer work, Surplus combines them one at a time per project. The next one starts when the
  combined run before it is merged or discarded. Review says which run that is.
- Automatic runs skip a project while the work of 3 of its tasks waits for you to merge or discard it. Other projects go on, and you can still
  start a run yourself.
- Agents change a project's README only when the task asks for it or when their change makes it wrong.
