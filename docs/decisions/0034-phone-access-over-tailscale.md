# 0034 — The dashboard on your phone, over Tailscale

- Status: accepted · Date: 2026-12-22

## Context
The user wants to see and control Surplus from their phone without a chat company reading along (Telegram bot
chats are not end-to-end encrypted). Plan §9.3 already names Tailscale for phone access. Surplus binds to
127.0.0.1 and refuses every Host header that is not local.

## Decision
1. **Surplus keeps listening on 127.0.0.1.** `surplus phone on` runs `tailscale serve`, which terminates HTTPS and
   forwards the user's own devices to it. Surplus never runs `tailscale funnel` (public), and refuses to turn on
   when its entry is funnelled.
2. **One extra host name.** The PC's `*.ts.net` name is stored in the `setting` table and compared on every request,
   so `on` and `off` need no restart. Any other name still gets 421. `off` clears the name before it calls
   Tailscale, so access ends even when Tailscale fails; open live-update streams end at their next event or
   within 15 s.
3. **Tailscale does not replace the sign-in.** The session cookie and CSRF checks are the same as on the PC. The QR
   code carries a one-time code (ADR 0020), never the API token. Phone codes last 5 minutes, because picking up a
   phone and scanning takes longer than the 60 s a desktop window needs. Cookies set over HTTPS are `Secure`.
4. **Existing `tailscale serve` config is never overwritten or removed**: `on` stops, `off` only removes an entry that
   is exactly Surplus's own.
5. `segno` (pure Python, no dependencies) draws the QR code in the terminal.

## Consequences
- The PC must be on, and the phone must run Tailscale on the same account (or be let in by the tailnet's rules).
- HTTPS certificates put the PC's name in public certificate logs.
- A signed-in phone keeps its cookie for 30 days. After a loss, `surplus phone off` blocks it, but turning phone access
  on again lets it back in unless the phone is also removed in the Tailscale admin console.
- No alerts: that stays with ntfy (ADR 0032) or Telegram (ADR 0026).
