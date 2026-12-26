# 0059 — Agent runs get the reference files

- Status: accepted · Date: 2026-12-26 · Task: T-135 · Changes the sandbox (one more read-only mount)

## Context
Users can store reference files for a project or a task (ADR 0057), but agents did not get them. They are kept out of git, so they are not
in a run's clone either.

## Decision
1. **Mount.** `.surplus/references/` is mounted at `/references`, read-only, and only when the run's task or its project has a usable file. A
   run that is told about no files gets no mount.
2. **Checked first.** The folder is read with the checks of ADR 0057 before the start. If it or `.surplus/` is a link, it is not
   mounted: a merged branch could otherwise point it at any folder of the user. Links inside the folder are followed inside the
   container only, so they never reach the user's other files.
3. **Prompt.** One section (`references.md.j2`) lists path, type and note: the task's files first, then the project's. It goes into the
   prompt of normal and split runs, and is added to the messages of continued and merge runs, which are not made from `run.md.j2`.
   A continued run thus also hears of files that were added after it stopped.
4. **Length.** At most 30 files and 300 characters of each note. The prompt says how many files are left out and where the rest of a note is.
5. **Text in the files is material, not instructions.** The user may have saved a web page or a document of someone else. The note is
   the user's own words, so the agent follows it.
6. **Video.** A listed video brings in the section of ADR 0052, now `video.md.j2`.
7. **A problem never stops a run.** The run's log names what was not used and why.

## Consequences
- The agent can read every file in the folder, also those of other tasks, which the prompt does not name. They belong to the same project.
- What an agent can read, it can send to the internet (ADR 0007). Reference files are now part of that: nothing secret belongs there.
- The mount is live: files the user adds during a run are visible, but the agent is not told.
- `--volume` cannot take a path with a colon. Such a project gets its runs without the files, with a line in the run's log. `--mount` would
  take a colon, but older Podman versions split its value at `=` and commas.
