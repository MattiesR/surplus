# 0035 — An installed app: notifications, and chat answers that survive a lost connection

- Status: accepted · Date: 2026-12-22 · Amends ADR 0023 (closing the page no longer stops an answer)

## Context
With phone access over Tailscale (ADR 0034) the user asked for an app with chat and notifications and "a connection
that is always open". Phones suspend a closed app and cut its connections, so no web or Tailscale connection can
stay open in the background.

## Decision
1. **An installable web app (PWA)**, not a native app: a manifest, icons and a small service worker on the same
   dashboard. No app store, no second UI, and updates arrive with Surplus. The service worker caches nothing; it
   shows notifications, and a readable page when the PC cannot be reached.
2. **Web Push for notifications.** The browser vendor's push service (Google, Apple, Mozilla, Microsoft) wakes the phone.
   - The text is encrypted for the device (RFC 8291). The vendor sees that something was sent, when, and its size.
   - It works without Tailscale; only opening the notification needs it.
   - The signing key is `VAPID_PRIVATE_KEY` in `secrets.env`, made on first use. The contact in the token is a
     placeholder, never the user's address.
   - The server posts to an address that a browser supplies, so only the known push services are accepted.
   - Encryption uses `cryptography` directly (about 40 lines, checked against the RFC's example) instead of
     `pywebpush`, which brings two HTTP stacks.
3. **ntfy's events and texts** (`WebPushNotifier` extends `NtfyNotifier`), plus finished chat answers that no visible page
   showed. Each device turns notifications on itself; at most 10 devices. `surplus phone off` forgets them all.
4. **Chat answers belong to the server.** An answer keeps running when the page goes away. The page reconnects by turn id
   and replays it. Stop and New chat still kill the CLI. The limits of ADR 0023 stay: read-only tools, one turn at a
   time, 30 tool turns, 10 minutes. Only the last answer is kept, in memory, so a restart loses a running one.
5. **When the app comes back** it opens a new live connection and refetches everything.
6. `uvicorn` stops waiting for open live streams after 5 s, so a connected phone cannot hold up a restart.

## Consequences
- An answer nobody waits for can use up to 10 minutes of quota; before, closing the page stopped it.
- iPhones allow notifications only in the app opened from the Home Screen (iOS 16.4 or later), which may ask to sign in once:
  the 401 page accepts a pasted sign-in link or code.
- The conversation itself is stored per device; phone and PC do not share it.
- A sign-in lasts 30 days, then the app needs a new code from `surplus phone link`.
