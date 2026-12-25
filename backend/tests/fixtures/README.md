# Recorded Claude Code output

The files in `chat/`, `probe/` and `runner/` keep the **shape** of output recorded with Claude Code 2.1.332 (`chat/session_missing.json`:
2.1.358). The values are made up: ids, times, reset times, use percentages, the plan type and the system version say nothing about
a real account or computer. Instruction text written by Anthropic is replaced by "Example ..." lines.

When you record a new file, before you commit it:

- number the ids: `00000000-0000-4000-8000-000000000001`, `msg_example0001`, `req_example0001`, `toolu_example0001`; hashes: zeros and a number
- use the reset times the other files have (2026-11-25 23:00 and 2026-11-29 08:00 UTC), and round other times to whole minutes
- replace percentages, paths, host names, account details and instruction text

`test_fixture_privacy.py` checks what a program can check: ids, hashes, instruction text, home folders and tokens.
