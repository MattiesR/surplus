## Unreleased — safe work can merge by itself, and fewer ideas · 2026-12-26

**Added**
- **Merge safe work without asking me**, a setting per project, off by default. Surplus merges a run by itself when the second agent finds it ready, the
  tests pass and the project did not change since the run started, and only after 20 checked runs. Never for Surplus's own code (ADR 0067).
- **Undo** for merged work, in Review and on the run's page. A new commit takes the work out; newer work stays. Works for merges made from now on.

**Changed**
- An agent adds at most two new ideas per run, no longer repeats what is in your backlog in other words, and asks for a test command only once
  (ADR 0068). Ideas you already have stay.
