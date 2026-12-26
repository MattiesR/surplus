# Changelog entries that are not joined yet

Every change adds its entry here as its own small file, and leaves `docs/changelog.md` alone. Changes that are made next to each other
then never conflict in the changelog when they are merged.

- Name the file after the task: `T-123.md`. If that file already exists and belongs to an earlier change, use `T-123-2.md`. Without a task,
  use a few words: `faster-start.md`.
- Write what the user notices, in the same form as the entries in `docs/changelog.md`. The first line needs the date at its end:

```markdown
## Unreleased — what changed, in a few words (T-123) · 2026-12-31

**Added**
- What the user can do now.
```

`make changelog` puts all entries at the top of `docs/changelog.md` and removes their files: newest date first, and the highest task
number first within a day. It never changes existing entries, and when one file is not right, it says which one and changes nothing. Run it on
`main`, for example before a release, and commit the result. Do not run it in a task's branch: that brings the conflicts back.
