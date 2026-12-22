# 0032 — ntfy push channel (Phase 6, second channel)

- Status: accepted · Date: 2026-12-22

## Context
Plan §10.1 lists ntfy as a free push channel, good for alerts. Telegram (ADR 0026) is the two-way channel. Some
users want pushes without a Telegram account, or a second channel that rings for alerts. ntfy's action buttons
call an HTTP URL, so a two-way ntfy would need Surplus to be reachable from the phone (Tailscale or a public URL).
That is an open port and more permissions, which the plan keeps out of v1.

## Decision
- **Opt-in by one secret.** `NTFY_URL` in `~/.config/surplus/secrets.env` turns pushes on.
  - It is the full topic URL: `https://ntfy.sh/<long random topic>`, or a self-hosted server
    (`https://host/prefix/topic`).
  - A protected server takes `https://user:password@host/topic`, or `https://:tk_TOKEN@host/topic` for an
    access token. httpx sends both as Basic auth.
  - `surplus ntfy url` reads it hidden, checks it and writes the file at 0600. `surplus ntfy test` sends a
    test push, `surplus ntfy status` says on or off, and `surplus ntfy off` removes the line.
  - The server reads it again before every push. Setting, changing or removing it needs no restart. A changed
    URL closes the old HTTP client.
- **The URL is a secret.** On ntfy.sh, anyone who knows the topic can read and send pushes.
  - It is never logged, printed, or returned by the API. The CLI only says "stored".
  - httpx's request log is silenced. Every send error becomes `NtfyError("publish: <type>")` or
    `"publish: HTTP <status>"`, without the exception's own text or cause, which could carry the URL.
  - A bad URL is logged once as `ntfy.bad_url` with the reason only.
  - Like the Telegram token, it never reaches a run container: only `CLAUDE_CODE_OAUTH_TOKEN` is passed
    (ADR 0006).
- **HTTPS only.** Plain `http://` is refused, so the topic and the pushes never cross the network in clear text.
  A URL with a query or fragment is refused too, because the topic must be the last path segment.
- **JSON publish.** A POST to the server root with `{topic, title, message, priority, tags}`. Unlike ntfy's
  header form, JSON keeps UTF-8 titles (·, emoji) intact. Messages are clipped to 4000 bytes, because ntfy turns
  longer ones into attachments.
- **One way, no buttons.** Each push says where to act: the dashboard, Telegram or `surplus runs`.
- **The same messages as Telegram** (`notify/messages.py`, shared run view in `notify/views.py`):
  - `run.reported`: the run report (priority 3). Then each still-open question of that run, with its options
    and the recommended one (priority 4).
  - `project.paused`: the circuit breaker paused a project (4).
  - A failed run, with its error (4).
  - Limit readings stale for more than 24 h (4), then once when they are back (2).
  - Idle agents waiting for the user (3), at most once per 6 hours.
- **Independent of Telegram.** Both channels send when both are set up. The ntfy notifier subscribes to the
  event bus itself and has its own one-minute timer for stale readings.

## Not built
- The daily digest and question reminders stay Telegram-only. They keep "already sent" state in the
  `setting` table, which is tied to the paired chat.
- No dashboard card yet: ntfy is set up from the CLI.
- Email (SMTP/IMAP) is still to come.

## Consequences
- A leaked `NTFY_URL` lets someone read the pushes: run summaries, task titles and questions. It does not let
  anyone control Surplus, because nothing ntfy sends ever reaches Surplus. The fix is `surplus ntfy url` with a
  new topic.
- Pushes go to a third-party server (ntfy.sh) unless the user self-hosts. The README says so.
- Tests use a fake `NtfyApi` and `httpx.MockTransport`. No test reaches ntfy.
