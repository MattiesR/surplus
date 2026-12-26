# 0057 — Reference files for a project or a task

- Status: accepted · Date: 2026-12-25

## Context
"Make it look like this screenshot" had no place in Surplus: a task is one line of text. The user needs to give a project or a task
images, PDFs, videos and notes, from the dashboard, from a phone, or by copying a file into a folder.

## Decision
1. **Folders.** `.surplus/references/` holds files for the whole project, `.surplus/references/T-012/` those for one task. There is no index
   and no database table: every list is read from disk, so a file copied in by hand is as good as an upload.
2. **Notes** are text files next to the file, `.<name>.note`: one line, at most 1000 characters. One file per note, so nothing has to be kept in
   step, and a damaged note never costs a file.
3. **Types:** png, jpg, webp, gif, pdf, mp4, webm, mov, txt and md, by name and by content (`surplus/files.py`, shared with ADR 0056).
   No SVG and no HTML: both can hold scripts, and a screenshot does the same job. No HEIC: agents cannot read it.
4. **Limits:** images and PDF 50 MB, video 200 MB, text 2 MB, and 1 GB per project. They are constants, and the list returns them, so a page can
   check a file before it sends it.
5. **Upload:** `POST …/references?name=…&task_id=…&note=…` with the file itself as the body. A multipart form would need one more dependency
   and would first be saved whole in `/tmp`. The body goes to a hidden file in the same folder and gets its name only after all
   checks. A taken name gets a number (`image-2.jpg`), because phones give every photo the same name; nothing is ever replaced.
6. **Safety.** Names with slashes, a leading dot or invisible characters are refused. Every path component is opened with
   `O_NOFOLLOW`, for reading, writing and deleting. Things in the folder that are not usable are listed with the reason.
7. **Serving:** the type that was checked, `nosniff`, and Markdown as plain text with a CSP `sandbox`. Range requests work.
8. **Git.** The folder gets a `.gitignore` with `*` when a project is made, and when Surplus starts or sees the folder, for projects that track
   `.surplus/`. A `.gitignore` that is already there stays as the user left it.
9. **Task numbers.** A new task never gets a number that still has a folder here. Otherwise deleting the last task would give its files to
   the next one. Files of a deleted task stay until the user deletes them.

## Consequences
- Agents get the files since ADR 0059.
- The dashboard has pages for them since T-136. Uploads run one after the other in an app-wide queue (`frontend/src/lib/uploads.ts`), so
  they go on when the user opens another page. The New project wizard creates the project first and then hands its files to that queue: a
  file that fails waits on the project's References tab, and the project is there. Closing the browser tab loses unsent files, after a warning.
- `GET /api/system` returns the same limits as the list, because the wizard checks files before there is a project.
- The help chat can read these files, like everything else in `.surplus/`. It can only read, and treats text in files as data.
- A file that was already committed before the `.gitignore` existed stays in git; the user has to remove it.
- Two Surplus servers on one project could together pass the 1 GB limit: the lock is per process.
