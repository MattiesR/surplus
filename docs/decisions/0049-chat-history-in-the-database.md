# 0049 — The chat history lives in Surplus

- Status: accepted · Date: 2026-12-23 · Replaces decision 4 of ADR 0041; extends ADR 0023 and 0035

## Context
ADR 0041 kept the last 15 chats in each browser, so the PC and the phone had different histories. The user chose one history in Surplus's
database (r54 Q2), and asked that opening the chat does not bring up the iPhone keyboard (r54 Q3).

## Options
Who writes the history:
1. **The server, while it answers.** The answer is stored even when every page is closed.
2. The page sends its finished chat. Less change, but a phone that is locked during an answer never stores it, and two devices overwrite
   each other.

## Decision
1. **Option 1.** Migration 0011 adds `chat` and `chat_message`. A question is stored before Claude gets it; its answer is stored every 3
   seconds and when it ends. Until then the stored answer says "Interrupted.", so nothing needs repair after a crash.
2. **`POST /api/chat` takes a `chat_id`, no longer a `session_id`.** The server looks up which CLI session to resume, so every device
   continues the same one. A chat that was deleted elsewhere gives 404 and is not silently started again.
3. **`GET /api/chats`, `GET` and `DELETE /api/chats/{id}`.** Deleting stops an answer that is still running in that chat. The event
   `chat.changed` carries only the id; open pages then read again, and follow an answer that was asked on another device.
4. **Limits.** The 50 newest chats are kept. One chat keeps 400,000 characters: its oldest questions and answers go first, while Claude's own
   session still knows them. One answer keeps 100,000 characters; a cut-off one is marked as an error, so a cut-off draft cannot be applied.
   That bounds the whole history to about 20 million characters.
5. **Import once.** When the chat first opens in a browser that still has chats, it sends each to `POST /api/chats/import` and forgets it
   only after Surplus has it. The browser's own id is the key, so sending one twice adds it once. Imported times are never in the future.
   A session id that is not a UUID is dropped, because it would become an argument of the CLI.
6. **The browser remembers only which chat it showed last.** That stays per device.
7. **Focus.** The chat puts the cursor in the question box only when the device has no touch input at all. The earlier check looked at
   the main pointer only.
8. **A chat outlives its CLI session** (added 2026-12-24, T-129). When the CLI no longer has the session, or none was stored, the question
   goes to a new session together with the chat's earlier messages, read from the database and never from the browser. They stand in an
   `<earlier_messages>` block after the state block: at most 40,000 characters (about 10,000 tokens), 8,000 per message, the oldest
   exchanges left out first. The new session is stored, so this is paid once. A session that can be resumed never gets the block. The CLI
   names a missing session (`startup_failure_reason: resume_target_not_found`) before it asks the model, so the failed try costs no
   quota. The user sees a notice above the answer (ADR 0041). Any other error is shown as before and starts nothing new.
   `test_chat_history.py` checks this with the real CLI.

## Consequences
- Questions and answers are now in `surplus.db`, readable by whoever can read that file, like the CLI's own session files. They are never
  logged, and `surplus export` (ADR 0042) leaves them out.
- Deleting a chat does not delete the CLI's session file, as before.
- A laptop with a touch screen no longer gets the cursor in the question box by itself; it takes one click.
- A chat whose CLI session is gone goes on in a new session, from the stored messages (T-113, ADR 0041). Claude then knows only the
  messages, not the files it had read for them.
- The CLI flags and the folders the chat can read are unchanged.
