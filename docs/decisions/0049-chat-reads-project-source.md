# 0049 — The chat reads the source code of the project it is about

- Status: accepted · Date: 2026-12-23 · Backlog T-108 · Amends ADR 0023 and 0041

## Context
The chat could tell how far a project is, but it saw only the project's `.surplus/` folder and could not check the code. Asked in
r54 (Q1), the user chose: "Let it read the source code of the project the chat is about, read-only". A project folder holds more
than source code: `.env` files, keys, and a `.git` folder with old commits and sometimes a token in a remote URL. `--restricted`
alone lets the chat read all of those.

## Options
How secret files stay unreadable:
1. **The CLI's own `Read` deny rules**, passed with `--settings`.
2. Copy the allowed files to a temporary folder and give the chat that. Independent of the CLI's rules, but slow for large projects,
   and answers would cite paths that do not exist for the user.
3. Only ask for it in the system prompt. Not a guarantee.

## Decision
Option 1. The tools stay `Read,Glob,Grep`, and all other flags of ADR 0023 stay.

1. **One project's folder.** `--add-dir` gets the folder of the project chosen in the chat, or of the open page when nothing was
   chosen. Other projects stay limited to `.surplus/`. It is decided for every question, so a chat that moves to another project
   loses the first folder.
2. **Secret files are denied everywhere**, by name and at any depth (`SECRET_NAMES` in `chat/source.py`): `.git`, `.env*`, keys and key
   stores, and credential files of common tools. The rules also hold for the Surplus repository and every `.surplus/`, so the chat
   can read less there than before. Templates such as `.env.example` are included, because they sometimes hold real values.
3. **A folder that holds more than the project is refused.** The check for agent folders (`check_path_safe`: home, system folders,
   Surplus's own data) runs again for every question, because projects found by the scan never had it. A folder that holds another
   registered project is refused too: its source would come along. The chat then keeps to `.surplus/`, and the state block says why.
4. The state block names the readable folder, so conversations that keep their old system prompt know it as well.

## Verified
With CLI 2.1.357, the chat's real flags, and a scripted model API on localhost (no quota): the project's source is readable. Every
denied name is refused by Read and left out of Grep and Glob results, also in upper case, in subfolders, through `..`, and through a
symlink with an innocent name. A symlink to another project is refused, and the project's own `.claude/settings.json` widens nothing. A
resumed session could read only the folders of its new turn. Without the deny rules the same secret files were readable.
`test_chat_source.py` repeats all but the last two checks in `make check` where the CLI is installed, so a CLI update that changes
the rules shows up there.

## Consequences
- The rules go by file name. A password inside an ordinary source file can be read, and is then sent to Claude like any other code
  the user opens in Claude Code. The system prompt asks not to repeat it; that is a request, not a guarantee.
- Source code can hold injected instructions. The chat has no tool that writes or reaches the network, the panel loads no images
  from answers, and a draft still needs the user's click. What remains is a misleading answer or a link the user would have to click.
- What a conversation already read stays in that conversation when it moves to another project.
- The chat sees the user's working copy, not the branches of runs that wait for review.
