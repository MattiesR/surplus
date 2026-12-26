# 0067 — Surplus can merge safe work by itself

- Status: accepted · Date: 2026-12-26 · Extends ADR 0037 and ADR 0064

## Context
Finished work waits for the user, also when a second agent found it ready and the tests pass. New work then starts from old code, and
after three waiting tasks a project gets no automatic runs at all (ADR 0066).

## Decision
1. **Off by default, per project** (`auto_merge` in project.md).
2. A run is merged without the user only when all of this is true (`runner/auto_merge.py`, pure):
   - the checker's verdict is Ready, Surplus's own test run passed, and the report asks nothing;
   - 20 runs have been checked, over all projects;
   - the project's branch is still exactly what the run started from. What is merged is then what was tested, and a conflict is impossible;
   - it is not Surplus's own source, whose merged code runs outside the sandbox;
   - it changes no file that programs on the computer act on without being asked (`.claude/`, `CLAUDE.md`, `.mcp.json`, `.vscode/`, `.envrc`,
     `.husky/`, `.github/`, …).
   The question is asked inside the merge lock, so of two runs that end together only the first is merged.
3. Everything else waits in Review as before. The run's log says why.
4. **Undo**, for every merge made from now on: a new commit takes the work out again. History and newer work stay. When newer work or
   uncommitted changes touch the same lines, nothing changes and the user is told. The task becomes a proposal again, so that no
   automatic run repeats it before the user has looked.

## Not chosen
- Running the tests again on the combination when the branch did move: it needs a container after the run has ended. Until then, of several
  runs that work side by side in one project, only the first is merged by itself.
- Undo by resetting the branch: it would throw away newer commits.

## Consequences
- A checker that is wrong now has an effect. The tests, the 20 runs and the undo limit that.
- Nothing stops an agent from changing scripts that the user starts later (such as a Makefile). That was so with a quick look before merging, too.
