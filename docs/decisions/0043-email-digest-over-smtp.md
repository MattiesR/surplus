# 0043 — The daily digest by e-mail, over SMTP (outbound only)

- Status: accepted · Date: 2026-12-23

## Context
Plan §10.1 makes e-mail the channel for digests. Telegram (ADR 0026) has a digest, but only for its paired chat.
SMTP needs a login that often opens a whole mailbox, so how that password is handled matters most here.

## Decision
- **Opt-in in two steps.** `SMTP_*` in `~/.config/surplus/secrets.env` says where to send (`surplus email setup`), and a
  time (`surplus email digest 08:00`) turns the digest on. Neither alone sends anything. Changes need no restart.

  | Setting | Meaning | Default |
  |---|---|---|
  | `SMTP_HOST` | mail server | none: not set up |
  | `SMTP_PORT` | port | 587 |
  | `SMTP_SECURITY` | `starttls`, `tls` or `none` | `tls` on port 465, otherwise `starttls` |
  | `SMTP_USER`, `SMTP_PASSWORD` | login: both or neither | no login |
  | `SMTP_FROM` | sender address | `SMTP_USER` |
  | `SMTP_TO` | the one recipient | `SMTP_FROM` |

- **The password never leaves the mail login.** It is not logged, printed, returned by the API or passed to a container.
  The CLI reads it hidden. The settings object leaves it out of its `repr`. A server's reply may repeat what it was sent,
  so an error keeps only a fixed sentence plus the SMTP code or the error's type. Addresses are not logged either.
- **Encrypted, with a checked certificate.** A server that offers no STARTTLS gets no login and no mail. `none` is refused
  unless the server is on this computer (a local relay).
- **The same digest as Telegram.** `notify/digest.py` builds it for both; `messages.digest_text` writes it. It holds counts
  and percentages only: no project names, task titles or report texts pass through the mail provider.
- **Little metadata.** The greeting and the Message-ID do not carry this computer's name.
- **Once a day.** It is due for 2 hours after the chosen time, as in Telegram. The day is saved in the `setting` table
  (`email_digest`, `email_state`; no migration) after the server accepted the message.
- **Failures.** A temporary one (no network, a 4xx code) is retried every 15 minutes while the digest is due. A permanent one
  (login, address or certificate refused, a 5xx code) is not retried that day unless the settings change, so a wrong
  password cannot lock the account.
- **Standard library only** (`smtplib`, in a thread): no new dependency.

## Not built
- IMAP: replies are not read, so an e-mail cannot control Surplus. The digest says so.
- Run reports, questions and alerts by e-mail, and a dashboard card. Setup is CLI only, like ntfy.

## Consequences
- With Telegram's digest on too, both arrive. They have separate times.
- If the connection breaks just after the server accepted the message, but before it said so, the retry can deliver a
  second copy. That is better than a lost digest.
- Providers with two-step login (such as Gmail) need an app password. Providers that only accept OAuth do not work.
- `secrets.py` can now replace several settings in one step, and quotes a value whose own outer quotes would get lost.
- Tests run against a fake SMTP server on 127.0.0.1 (`tests/fixtures/fake_smtp.py`) with real TLS. None reaches the network.
