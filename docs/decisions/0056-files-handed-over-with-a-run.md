# 0056 — Agents hand over images, HTML and video with a run

- Status: accepted · Date: 2026-12-25 · Changes the sandbox (one more mount) and what the API serves

## Context
An agent could only answer in text. A mockup, a recording or a slide deck had no place: a file in the clone ends up in a commit on
the user's branch, and everything else is lost with the container. These files come from an agent, so they are untrusted: they
may be links to the user's own files, and HTML may contain any script.

## Decision
1. **A folder per run.** The container gets the run's own empty folder at `/media` (rw), next to the clone and not in it. Nothing else
   from the host becomes visible. A continuation gets its parent's folder (moved, so no link is ever followed).
2. **The report lists the files.** `media: [{file, caption, option}]` on the report and on each question, all optional. A malformed
   entry never costs the run its report. `option` may be the option's letter or its text; it is stored as the full text.
3. **Only listed files are kept** (`runner/media.py`), in the project's `.surplus/runs/media/r<id>/`, under flat, safe names. That folder has
   a `.gitignore`, for projects that track `.surplus/`. The agent's own folder goes when the run is merged, discarded or continued.
4. **Nothing in `/media` is trusted,** also because the container still runs. Every path component is opened with `O_NOFOLLOW`, only
   regular files are read, size is counted while copying, and the type is checked on the copy.
   Limits: 20 files, 50 MB each (10 MB for HTML and SVG), 100 MB per run.
5. **A file that cannot be kept is logged** in the run's log, with the reason. It never fails the run.
6. **`GET /api/runs/{id}/media/{name}`** serves them, behind the normal sign-in, with Range support.
   - HTML and SVG get a CSP `sandbox` without `allow-same-origin`, and `default-src 'none'`: no cookies, storage, dashboard or network.
   - A sandboxed page with scripts can still send its own window to another address, which is a request too. So scripts run only in a
     frame (`Sec-Fetch-Dest: iframe`), and the dashboard's own page has `frame-src 'self'`, which stops that. Opened directly, HTML
     shows without scripts.

Checked in Chromium with a hostile page: cookies, storage, the parent page, fetch, beacon, images, scripts, frames, WebSocket, a refresh
tag and navigation were all blocked. Creating a WebRTC connection object is still possible: Chromium ignores `webrtc 'block'`. The page holds
only what the agent, which had internet access itself, put there.

## Consequences
- The dashboard shows the files with their question, on the Review page and on the run page (T-137, `components/Media.tsx`).
  `prompt.MEDIA_DIR` (ADR 0051) is still None, so agents still ask questions in text. To switch that on (T-162), set it to
  `container.MEDIA` and drop the last point of "Files to hand over".
- The page that shows HTML must use a frame, also for full screen. `<iframe sandbox="allow-scripts">` is enough; never add
  `allow-same-origin`.
- The self-contained check on HTML helps the agent find mistakes; it does not see what scripts load. The CSP is the protection.
- Kept files are deleted 90 days after the last change to a finished run (ADR 0058).
