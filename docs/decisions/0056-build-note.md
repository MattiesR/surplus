# 0056 — The dashboard says when its pages need a build

- Status: accepted · Date: 2026-12-25 · Task: T-186

## Context
The server sends the built pages in `backend/surplus/static/`, which git ignores. After a merge that changes `frontend/`, they stay old
until `make build`. The restart note (ADR 0053) does not cover this: a restart does not change the pages.

## Options
1. **Compare dates** of the sources and the built pages. A checkout sets new dates, also on files with the same content.
2. **Compare a hash of all of `frontend/`**. Tests, and types that leave no trace in the pages, would ask for a build that changes nothing.
   The build and the server would also need the same list of exceptions.
3. **Let the build record what it used**: each file with its hash. The server only compares.

## Decision
Option 3.

1. A small Vite plugin (`frontend/build/builtFrom.ts`) writes `built-from.json` next to the pages. It lists the modules in the build,
   `index.html`, `public/`, the Vite configuration and `package-lock.json`. It works for `make build` and for `npm run build`.
2. `BuiltPages` (`surplus/source.py`) compares that list with the files that are there now. A new file in `public/` counts too.
3. `GET /api/status` has `rebuild`: null, or whether the npm packages changed as well. In that case `make install` must come first.
4. The Dashboard page shows a note with the command, below the restart note. Surplus does not run the build by itself.

## Consequences
- The note goes away after the build, and also when the change is reverted. An open page must be reloaded to get the new version.
- Pages built before this version have no list, so they count as old. They cannot show the note themselves: the first build is by hand.
- There is no note without built pages (the server then says so itself) or without `frontend/` (an installed package).
- With `make dev`, the note is about the built pages, not about the ones Vite serves.
- `@types/node` is a new development dependency, because the plugin reads files. It is not part of the pages.
