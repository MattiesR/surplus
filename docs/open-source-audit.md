# Open-source audit: private data and licenses (T-155)

- Checked: 2026-12-25 · commit `f05dddb` · all 236 commits and 1,896 file versions reachable from `main`
- Nothing was published, no history was rewritten and no license was added. The two choices at the end are the owner's.
- This file will be public too, so it names places and never repeats the private value or any secret.
- Line numbers are those of the commit that adds this file. This is a technical check, not legal advice.

> **Update 2026-12-25 (T-177): items 2-7 are cleaned in the current files.** The list below describes the files as they were at the
> audit, so its line numbers no longer match. Real figures, times, ids and quotes are gone or made up; the technical findings stay.
> `backend/tests/test_fixture_privacy.py` keeps real ids, paths, tokens and instruction text out of the recorded output.
> The old values are still in the git history, and so is item 1 (the commit data). The owner chose AGPL-3.0 and a new public
> repository with one commit of the cleaned files, so neither goes along.

## Result

| Question | Answer |
|----------|--------|
| Secrets in the files or the history? | None found |
| Absolute paths of the owner's PC? | One, shortened, but it names another private project |
| Personal data? | The owner's name and e-mail address in the commit data; usage figures and habits in the docs |
| `.surplus/`? | Never committed. The folder itself could not be checked here |
| A dependency that blocks a license or commercial use? | None. Two LGPL packages have conditions when they are shipped along |
| Current license | None, so nobody else may use, copy or change the code yet |

**Before publishing:** publish from a new repository (item 1), and scan again.

## Private data

### Must be decided or removed
1. **Name and e-mail address in the commit data.** 92 of the 236 commits have the owner's full name and an address of an
   institution as author and committer. No file or commit message contains them. See it with `git log --format='%an %ae' | sort | uniq -c`.
   The other 144 commits use the made-up `agent@surplus.invalid`. A cleaned file does not change this: it is in the history.
2. **The name of another private project**, in a shortened path: `docs/spikes/01-jsonl-schema.md:25`. It has been there since the
   first commit, `3bb6064`, so removing the line leaves it in the history.

### Personal, not secret
3. **How much and when the owner uses Claude:**
   - `docs/decisions/0025-forecast-truth-and-risk.md:6-28` and `:47-48`: use per week over eight weeks, and the week of a deadline
   - `docs/decisions/0022-log-backfill-and-whole-week-need.md:5-14` and `:41-42`: first day of use, history and forecast
   - `docs/decisions/0026-telegram-bot.md:6-12`: an afternoon on which agents waited for the owner
   - `docs/spikes/01-jsonl-schema.md:7`, `:44-46`, `:52` and `docs/changelog.md:795`: number of projects and sessions, models used
   - `docs/changelog.md:469` and `CLAUDE.md:51`: one week's figure and the measured conversion
   - comments in `backend/surplus/simulator/profiles.py:60`, `backend/surplus/predictor/span.py:4` and
     `backend/surplus/optimizer/budget.py:207`
4. **Account details:** the plan type and exact reset times, in `docs/spikes/02-percent-sources.md:3` and `:43`,
   `docs/spikes/reset-times.md:3-14`, `IMPLEMENTATION_PLAN.md:46`, `:48` and `:234`, and `backend/tests/fixtures/probe/`.
5. **Time zone, working hours and choices:** `docs/spikes/reset-times.md:3`, `docs/decisions/0015-user-answers-before-phase-5.md:8-20`,
   and `CLAUDE.md:22` and `:51`. The commit times also show when the owner works. Literal quotes of the owner:
   `docs/decisions/0024-run-while-active-and-parallel-runs.md:13`, `docs/decisions/0038-user-activity-does-not-stop-running-agents.md:10`
   and `docs/decisions/0050-chat-reads-project-source.md:7`.
6. **The PC and home network:** `docs/spikes/03-04-container-and-sandbox.md:10`, `:20` and `:30` (user id, a common router address, free
   disk space), and `CLAUDE.md:133-140` (system version, disk type).
7. **Recorded Claude Code output** in `backend/tests/fixtures/{chat,probe,runner}/`: session, message and request ids, a kernel version and
   use percentages. There is no login, e-mail address, account id or host path in it. The ids give no access, but Anthropic could
   link them to an account; made-up ids are safer. `runner/container_session.jsonl:4` and `:13` also contain instruction text
   written by Anthropic, which the owner cannot license to others. The tests need its shape, not its words.

### Possible secrets: all checked, none real
Two scans were done: own patterns (API keys, tokens, private keys, logins in links, calendar links, long random strings) on every
file version and commit message, and `detect-secrets` on the current files and on text that only older versions have. No
value was sent anywhere. These hits are harmless, but a public secret scanner may report them:

| Place | What it is |
|-------|------------|
| `backend/tests/test_webpush.py:32-47` | The published example keys of RFC 8291 |
| `backend/tests/test_ntfy.py:25-26`, `:75-76`, `:136` | Made-up topics and tokens |
| `backend/tests/test_email.py:37`, `test_calendar.py:39`, `test_export.py:45`, `test_runner_service.py:34` | Made-up values that tests use to prove nothing leaks |
| `backend/tests/test_runner_units.py:428`, `docs/decisions/0032-ntfy-push-channel.md:15` | Example links with a login |
| `backend/surplus/notify/pairing.py:26` | The letters a pairing code is made of |
| `backend/surplus/secrets.py:20-21` | Names of settings, not values |

Addresses, host names and `/home/...` paths in tests are made up as well (`example.org`, `/home/x`, `/home/me`). The four PNG icons
are plain images.

### Not covered: check these on the owner's PC
- **`.surplus/`** holds answers, run reports and the backlog. No reachable commit has ever contained it, but it is only excluded by a
  local git setting. Pushing leaves it out; **copying or zipping the folder does not.**
- **Branches that are not in `main`**, and any stash. Push one checked branch, never `--all` or `--mirror`.
- Everything merged after the commit above, such as the tester guide of T-146 and ffmpeg in the agent image (T-139).

These commands show places, not values. Run them in the project folder just before publishing:

```bash
git ls-files .surplus; git log --all --oneline -- .surplus     # both must print nothing
grep -rnoE '/(home|media|mnt|Users)/' .surplus                 # absolute paths
grep -rlE 'sk-ant-' .surplus                                   # Claude tokens
uvx --from detect-secrets detect-secrets scan --no-verify --all-files .surplus \
  | python3 -c "import json,sys; [print(f, h['line_number'], h['type']) for f, hs in json.load(sys.stdin)['results'].items() for h in hs]"
```

Leave out `--no-verify` and `detect-secrets` tests what it finds against online services.

## Licenses of the dependencies

Read from the installed packages and `frontend/package-lock.json`, at the locked versions.

| Group | Packages | Licenses |
|-------|----------|----------|
| Python, needed to run | 38 | MIT, BSD, ISC, Apache-2.0, PSF-2.0, and **2 × LGPL-3.0-or-later** |
| Python, development only | 18 | MIT, BSD, Apache-2.0, and 3 × MPL-2.0 (`certifi`, `hypothesis`, `pathspec`) |
| npm, in the dashboard | 174 | MIT, ISC, BSD-3-Clause |
| npm, development only | 176 | Mostly MIT; 12 × MPL-2.0 (`lightningcss`, a build tool), Apache-2.0 and other permissive ones |

All of them can be used with MIT, Apache-2.0 and AGPL-3.0, and all allow commercial use. None is GPL or AGPL. `numpy` ships a math
library with parts of GCC, whose license has an exception that allows use in any program.

### The LGPL packages
`recurring-ical-events` 3.10.3 and `x-wr-timezone` 3.0.0, which it brings along. Both calendar readers use the first one
(`backend/surplus/collector/sources/calendar.py`, `ics.py`), unchanged and as a separate package.

- **Publishing the source:** no duties for Surplus's own code. The packages are not in the repository; `uv` downloads them from PyPI.
- **Selling or shipping Surplus with the packages inside**, also as closed source: allowed. Say that they are used, add the LGPL and GPL texts,
  let users replace them with their own version, and do not forbid reverse engineering for that purpose. A normal
  Python install meets the replacement rule. A single-file program makes it harder.
- **Changing the packages themselves:** a changed version that is shipped must stay under the LGPL, with its source.

There is no need to remove them. If they ever get in the way, make calendar support an optional extra.

### When something is shipped that is not just source
- A package with the built dashboard contains npm code, so it must include those license notices. Nothing collects them now.
- The agent image is built on each user's PC. Offering a finished image would add the duties of its Debian packages, some of them GPL.
- Claude Code is not part of the repository or the image, and must not be added: it is Anthropic's.

## MIT, Apache-2.0 or AGPL-3.0

| | MIT | Apache-2.0 | AGPL-3.0 |
|---|-----|------------|----------|
| Others may use and sell it | Yes | Yes | Yes, under the same license |
| Others may make a closed version | Yes | Yes | No |
| Changed version offered as an online service | May stay closed | May stay closed | Its users must be offered the source |
| Patent permission | Not mentioned | Yes, and it ends for those who sue over patents | Yes |
| Name "Surplus" | Not mentioned | Gives no right to the name | May be limited with an extra term |
| Duties for others | Keep the notice | Keep the notices, mark changed files | Share the source of what they distribute |
| Companies willing to use it | Most | Most | Fewer: many forbid AGPL |
| The owner can sell a closed version | Yes, and so can anyone | Yes, and so can anyone | Yes, and only the owner can |
| Outside contributions in that closed version | Yes, with their notice | Yes, with their notices | Only with the contributor's written permission |

**Going back:** a published version keeps its license for everyone who has it. Moving from AGPL to MIT or Apache later is easy while the
owner holds all rights. The other way only affects new versions; others can go on with the old one.

**Recommendation: AGPL-3.0**, because it keeps the most options for later commercial use: the owner can sell closed versions or
other licenses, and competitors cannot. Ask contributors for written permission before accepting code. If reach matters more than
protection, choose **Apache-2.0** rather than MIT, for its patent and name rules.

### What can weaken any of these
- **Who owns the code.** Agents made 144 of the 236 commits, and most others name Claude as co-author. Anthropic's consumer terms give their
  rights in the output to the user, but in many countries it is unclear whether AI-written code has copyright at all. Without
  copyright a license cannot be enforced. This hurts AGPL and selling licenses most.
- **School or employer.** The commit address belongs to an institution. Check whether its rules claim software made by its members.
- **Claude's terms.** The consumer terms, as shown to this run on 2026-12-25 (effective 2025-10-08; they can differ per region), say that
  the services may not be used "for any commercial or business purposes". The license of Surplus does not change that. Settle
  this before selling anything, with the open points in [compliance.md](compliance.md).

## The owner's choices
Answered on 2026-12-25: AGPL-3.0, and option A for the history. The choices as they were asked:

1. **License:** AGPL-3.0 (recommended), Apache-2.0 or MIT.
2. **History:**
   - **A. A new public repository that starts with one commit of the cleaned files (recommended).** The private repository keeps its
     history. No old name, address, time or project name goes along. The public sees no history from before.
   - B. Publish the full history. The name, address, work times and old file versions become public for good.
   - C. Clean the history in a separate copy and publish that. It keeps the story, but takes more work, and one missed place is public.

   For A, set a public author name and a no-reply address in the new repository before its first commit.

Still to do: add `LICENSE`, set the license in `pyproject.toml` and `frontend/package.json`, and scan again just before publishing.
