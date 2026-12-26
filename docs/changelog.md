# Changelog

## Unreleased — reference files in the dashboard (T-136) · 2026-12-26

**Added**
- A project has a *References* tab for screenshots, PDFs, videos and text files that every agent run on it can read. It also shows the
  files of its tasks, also of finished and deleted ones, and files in the folder that cannot be used, with the reason.
- Each open task in the Backlog (To do and Proposals) has a *Files* button with the number of its files. It opens them under the task.
- Add files with the file picker, by dropping them, or by pasting a screenshot anywhere on the page. On a phone, *Choose files* offers your
  photo library and *Take a photo* opens the camera.
- Each upload shows its progress and can be cancelled. A file that cannot be used is refused before it is sent. If an upload fails, you see why and
  can try again. Uploads go on when you open another page of the dashboard; closing the browser tab stops them, after a warning.
- Images show a thumbnail and open full screen, videos play in place, PDFs and text open in a new tab.
- Each file has a note that tells agents what to use it for. Removing a file asks for confirmation first.
- The last step of the *New project* wizard also takes files. They are sent when the project exists. If one fails, the project is still there and
  the file waits on its *References* tab to be sent again.
- API: `reference_limits` in `GET /api/system`.

**Changed**
- On a phone, the buttons of a task in the Backlog are below its text, which leaves more room for the text.

**Fixed**
- Two quick changes after each other in the Backlog no longer fail with "backlog.md changed on disk": the buttons wait for the first one.

Restart Surplus to use it.

## Unreleased — agents can ask with a mockup, animation or presentation (T-162) · 2026-12-26

**Changed**
- With *Feedback format* on automatic (the default), agents may now add files to a question when that makes the choice clearer: 2-3 mockup
  images for look or layout, an HTML animation or short recording for motion, and a short slide deck for a large decision. You see
  them with the question in the Inbox and on the Review page. Small choices are still asked in text.
- Every question must still make sense without its files, because Telegram and e-mail show only the text.
- The hint in the project settings no longer says that agents always ask in text.

Restart Surplus to use it. To keep a project's questions in text, set its *Feedback format* to text only.

## Unreleased — three possible themes for the dashboard, as a mockup (T-174) · 2026-12-26

**Added**
- `docs/design/themes/index.html` shows three themes: Calm, Mission control and Energy. Open it in a browser from disk; it needs no network. The
  bar at the top switches the theme, the page (Dashboard, Review, Inbox, a project's Backlog), desktop or phone width, and light or dark.
  All projects, runs and numbers are invented, and the same in every theme.
- A fifth page, Settings, shows where the settings cards go: in all three themes they leave the dashboard.
- Your use in Claude Code, your use in other apps and the agents' use each have a pattern (plain, stripes, dots) besides their colour.
- The embedded fonts have their own license, in `docs/design/themes/FONTS.md`.

**Known**
- The real dashboard does not change. Buttons that would change something do nothing in the mockup, and it leaves out details such as
  reordering tasks, the form for a new task, and the chat.

## Unreleased — files from a run show in the dashboard (T-137) · 2026-12-26

**Added**
- A question shows its files in the Inbox and on the Review page. Files that belong to an option are shown with that option, next to the
  other options (below each other on a phone), and you choose the option right there. Questions without files look the same as before.
- The Review page and the run page show the files of the run under its summary. The run page also shows the files of its questions, so you
  can still see them after you answered.
- Images and HTML pages open full screen. Videos have controls and never start by themselves. A PDF opens in a new tab.
- A file that is gone, for example because the run is older than 90 days, shows a short message.
- API: `media` on the questions of `GET /api/inbox` and on the runs of `GET /api/review`.

Restart Surplus to use it.

**Known**
- Agents are still told to ask their questions in text. Switching that on is a separate task (T-162).

## Unreleased — agents get the reference files (T-135) · 2026-12-26

**Added**
- Every agent run gets the reference files of its project and its task: they are in the container at `/references`, read-only, and the
  prompt lists each one with its type and your note, and asks the agent to open the ones that matter before it starts. This also holds for
  runs that split a task, continue an earlier run or solve a merge conflict (ADR 0059).
- When one of them is a video, the prompt also explains how to look at its frames.
- The run's log names a file that cannot be used, with the reason. That never stops a run.

Restart Surplus to use it. The runner image does not change.

**Known**
- The list has at most 30 files, those of the task first, and shows the first 300 characters of a note. The agent is told how to find the rest.
- The prompt never names files of other tasks, but the whole folder is mounted, so an agent could open them.
- A project whose folder has a colon in its path gets no reference files, because Podman cannot mount it.

## Unreleased — TypeScript's build cache is no longer in git (T-203) · 2026-12-25

**Changed**
- `frontend/tsconfig.tsbuildinfo` is ignored instead of tracked. `make check` and `make build` rewrite it, so it showed up as a change
  after every check and could conflict in merges. A test fails when a file that `.gitignore` names is tracked.

**Known**
- A run branch that started before this and also changed the file conflicts once when it is merged. Resolve it by deleting the file.

## Unreleased — old files from runs are cleaned up (T-207) · 2026-12-25

**Added**
- Once a day, and when it starts, Surplus deletes the files a run handed over (`.surplus/runs/media/r<id>/`) if the run is over and nothing
  happened to it for 90 days. A merge, a discard or a rating starts the 90 days again. To keep a file longer, copy it out of that folder.
- Files stay, however old, while the run waits for your review or one of its questions is open. Reports are never deleted; their
  links to deleted files stop working (ADR 0058).

Restart Surplus to use it.

## Unreleased — reference files for a project or a task (T-133) · 2026-12-25

**Added**
- Images (png, jpg, webp, gif), PDF, video (mp4, webm, mov) and text (txt, md) can be stored for a whole project, in `.surplus/references/`, or
  for one task, in `.surplus/references/T-012/`, each with an optional note on what to use it for. You can also copy files into these
  folders yourself: they are listed too, and one that cannot be used is listed with the reason (ADR 0057).
- API: `GET` and `POST /api/projects/{id}/references`, `GET` and `DELETE …/references/{name}`, `PUT …/references/{name}/note`.
- Limits: 50 MB for an image or PDF, 200 MB for a video, 2 MB for text, and 1 GB per project.
- Git ignores these files, also in projects that track `.surplus/`.

**Changed**
- A new task never gets the number of a deleted task that still has reference files.

Restart Surplus to use it.

**Known**
- The dashboard has no page for these files yet, and agents do not get them yet.

## Unreleased — agents can hand over images, HTML and video (T-134) · 2026-12-25

**Added**
- Every run has a folder `/media`, outside the git clone. Files the agent lists in its report, for the whole run, for a question or for one
  of its options, are kept in the project's `.surplus/runs/media/r<id>/` and linked from the run's report. Allowed are png, jpg, webp, gif, svg,
  pdf, mp4, webm and self-contained html: at most 20 files, 50 MB each and 100 MB together. A file that cannot be kept is named in the
  run's log with the reason, and never fails the run (ADR 0056).
- `GET /api/runs/{id}/media/{name}` serves these files. HTML and SVG cannot reach the dashboard, your sign-in or the network.

Restart Surplus to use it. The runner image does not change.

**Known**
- The dashboard does not show the files yet, so agents still ask their questions in text. Old files are not cleaned up.

## Unreleased — send tasks from a run that changed nothing (T-185) · 2026-12-25

**Changed**
- On the Review page, the main button of a run without commits now reads "Send 1 task" (or more) once you select or type one, and
  sends it without a merge or a merge question. "Send without merging" is hidden there. Runs with commits work as before.

## Unreleased — private details removed from the files (T-177) · 2026-12-25

**Changed**
- The docs, code comments, tests and recorded Claude Code output no longer contain the owner's usage figures, reset times, working hours,
  time zone, computer details, literal quotes or the name of another project (`docs/open-source-audit.md`, items 2-7). Surplus itself
  works as before.
- Recorded output keeps its shape, with made-up ids and values. A test fails when a new recording still has real ids, home folders, tokens
  or Anthropic's instruction text; `backend/tests/fixtures/README.md` explains how to clean one.

**Known**
- The old values are still in the git history. Publish from a new repository with one commit, as decided, not from this one.

## Unreleased — the dashboard says when Surplus needs a restart (T-176) · 2026-12-25

**Added**
- After a merge into Surplus's own repository, or any other change to its code, the Dashboard page shows that the running server still
  uses the old code, and the command that restarts it. It also warns when a restart would end active agent runs (ADR 0053).

**Known**
- A merge that changes the pages (`frontend/`) also needs `make build`. The dashboard does not say so yet.

## Unreleased — agents know how to look at a video (T-160) · 2026-12-25

**Added**
- When a task names a video file in its title, acceptance or notes (for example `docs/demo.mp4`), the run prompt explains how to look at
  it: one overview image of 12 frames first, then single frames where detail is needed (ADR 0052). Other prompts do not change.
- If the video or ffmpeg is missing, or the sound matters, the agent says so in its report and does not guess.

Restart Surplus to use it. Agents need the image with ffmpeg: run `surplus runner build` if you have not since T-139.

**Known**
- The video must be committed in the project, or be a link that ends in a video file name. Tasks have no list of reference files yet.

## Unreleased — `surplus doctor` notices an old runner image (T-161) · 2026-12-25

**Added**
- `surplus doctor` warns when `runner-image/Containerfile` has changed since the runner image was built, and names the command that
  updates it. `surplus runner build` now records on the image which Containerfile it used (ADR 0052).

**Upgrade**
- Images built before this version have no such record, so `surplus doctor` warns until you run `surplus runner build` once.

## Unreleased — ready to decide on open source (T-155) · 2026-12-25

**Added**
- `docs/open-source-audit.md` lists where private data is in the files and the git history, compares MIT, Apache-2.0 and AGPL-3.0, and
  checks the licenses of all dependencies. No secrets were found. Nothing was published, and no license is chosen yet.

## Unreleased — agents have ffmpeg (T-139) · 2026-12-25

**Added**
- The runner image has `ffmpeg` and `ffprobe`, so agents can take still frames from a video, which Claude cannot open itself,
  and make short recordings of their work (ADR 0051). The image grows by about 220 MB. Rebuild it with
  `surplus runner build`; until then agents keep using the old image, without ffmpeg.

**Known**
- Prompts do not mention videos yet: tasks cannot have reference files so far.

## Unreleased — a guide for beta testers (T-146) · 2026-12-25

**Added**
- `docs/beta.md` takes a tester from a fresh copy to a first reviewed run. It covers the requirements, what uses the subscription, the
  token risk (ADR 0007), pausing, removing Surplus and the known limits. It says that testers use their own subscription and should
  check its terms first.
- A test lets the real CLI parse every `surplus` command in the guide, so a renamed command or option fails `make check`.

**Fixed**
- The README said that a run stops when you become active. Since ADR 0038 only new automatic runs wait; running ones keep to
  their hard stops.

## Unreleased — a merge into Surplus no longer breaks runs until the restart (T-171) · 2026-12-25

**Fixed**
- Surplus reads the prompt templates once, when it starts. Before, merging a change to them into Surplus's own repository made
  every new run fail with "internal error: 'feedback_format' is undefined", and three failures in a row paused the project.
- Changed templates now take effect at the next restart, together with the code that belongs to them.

## Unreleased — agents know how to ask for your feedback (T-138) · 2026-12-25

**Added**
- The run rules tell agents how to ask: in text for small choices, and for a large or hard-to-reverse decision they ask before
  they build anything and make no commits. Every question must make sense as text, for Telegram and e-mail (ADR 0051).
- Project settings have *Feedback format*: automatic (default) or text only (`feedback_format` in `project.md`).

**Known**
- Agents do not make mockups, animations, videos or presentations yet. The rules for them are ready, but stay off until the
  dashboard can show files of a run.

## Unreleased — see which runs kept going while you worked (T-023) · 2026-12-25

**Added**
- The run page says when a run kept going while you used Claude yourself, and when you were first seen active. This counts for
  automatic runs and for runs you started by hand. A run that was stopped, or that started after your last use, is not marked.
- *Agent runs* on the dashboard lists such runs: those still working and those that ended in the last 24 hours, at most five.
- Runs from before this version have no mark: Surplus did not record it. Migration 0013 adds `run.kept_going_at`.

## Unreleased — agents leave room for the session you are in (T-100) · 2026-12-23

**Fixed**
- When you start working at an unusual time, the plan now assumes you go on at the same pace for 3 hours and keeps that room
  free (ADR 0046). Before, several agents working next to you could use it up, and in rare weeks you were blocked for the last 15
  minutes before the weekly reset. The week ends as full as before (0.1 pp difference at most).
- The plan's reasons say so while you work: "your pace of 3.0 pp per 15 min is kept free for the next 3 h".

**Known**
- With a weekly target of 100, a long unexpected session in the last hours before the reset can still need more than the 2 pp
  kept for you: 3 of 200 simulations of the irregular user.

## Unreleased — an old chat goes on when its Claude Code session is gone (T-113) · 2026-12-24

**Fixed**
- A question in an old chat got an empty answer, every time, once Claude Code no longer had the session of that chat: it deletes
  sessions after a while (30 days by default), and does not find them after the Surplus folder has moved. Now Claude goes on in
  a new session with the earlier messages of the chat, and a line above the answer says so (ADR 0041). Files that Claude
  had read are not part of it; it reads them again when needed.
- When the chat's CLI stopped before it read the question, the panel could say only "The answer failed". It now shows the reason.
- `surplus install` failed since the change below that installs missing packages: half of that change was missing.

## Unreleased — an old chat goes on when Claude has lost it (T-129) · 2026-12-24

**Fixed**
- Asking in a chat whose Claude session no longer exists gave an empty answer. Claude now gets the earlier messages from the chat stored
  in Surplus and answers in a new session (ADR 0049). The same happens for a chat that never had a session, where Claude did not
  know the messages you saw. Very long chats bring only their newest part.

## Unreleased — Insights: how full each week got (T-104) · 2026-12-23

**Added**
- Insights shows how much of the weekly limit each past week used, split into your Claude Code use, your chat and other apps,
  and Surplus's agents, with the average of the finished weeks (ADR 0050). *Table* shows every figure. The numbers come from
  `GET /api/insights/utilisation?weeks=8`.
- These weeks run from one weekly reset to the next. A week without readings stays empty, and "≥" marks a week that nobody
  measured near its end.

## Unreleased — the chat reads your project's source code (T-108) · 2026-12-23

**Added**
- A chat about a project can now read that project's source code, so it can answer questions about the code and check what a
  report claims (ADR 0050). It still only reads. Of all other projects it sees only the `.surplus` folder.

**Changed**
- The chat can no longer open secret files in any folder, Surplus's own included: `.env` files, keys, credentials and `.git`.
- When a project's folder also holds another project, your home folder or Surplus's own data, the chat keeps to `.surplus` and
  says why.

## Unreleased — the chat says when it cannot read a project's source code (T-109) · 2026-12-24

**Added**
- When a chat is about a project whose source code Claude cannot read, a line above the question box says so and why: the
  folder does not exist, is not a folder, cannot be opened (no permission, or a disk error), or lies outside what the chat may
  read (ADR 0041). You can still ask: goals, tasks and runs that Surplus knows are part of the question. `GET /api/chat` has the
  same reasons in `source_problems`.

**Fixed**
- On Python 3.12, one project folder without read permission could make every chat question fail. It is now skipped.

## Unreleased — the service installs missing packages itself · 2026-12-24

**Fixed**
- After a merge that added a Python package, Surplus did not start until `make install` was run. The service now runs
  `uv sync --frozen` before each start (ADR 0019). Existing installs: run `uv run surplus install` once.

## Unreleased — the same chats on your PC and your phone (T-107) · 2026-12-23

**Added**
- Your chats are kept in Surplus instead of in each browser, so every device lists, continues and deletes the same ones (ADR 0049). An
  answer that is still being written shows up on your other devices too.
- Chats that a browser already had move to Surplus the first time you open the chat in that browser.
- `GET /api/chats`, `GET` and `DELETE /api/chats/{id}`.

**Changed**
- The last 50 chats are kept (was 15 per browser). A very long chat loses its oldest questions and answers.
- On any device with a touch screen, opening the chat or getting an answer never puts the cursor in the question box, so the keyboard
  only opens when you tap it.
- A question that does not reach Surplus goes back into the question box instead of staying in the chat as a failed answer.
- `POST /api/chat` takes a `chat_id` instead of a `session_id`.

## Unreleased — days off and calendar for the v2 forecast (T-033) · 2026-12-23

**Added**
- A "Days off and calendar" card for the v2 forecast (ADR 0049). v1 does not use either.
  - **Days off:** enter dates or ranges, past ones too. v2 learns from past days off how your usage changes on one. They do
    not start or stop agents; holiday mode still does that. Also `surplus days-off FIRST [LAST] [--remove]`.
  - **Calendar:** store your calendar's private ICS link with `surplus calendar url --on-demand`, then press *Refresh calendar*
    or run `surplus calendar refresh`. Surplus never fetches this one by itself. It keeps only the times of busy events. This
    calendar can only raise the P90 forecast, never lower it. It is separate from the hourly calendar below (T-042): set up
    one of the two. `surplus calendar status` shows both and `surplus calendar off` removes both.
- The daily backtest scores v2 with your days off and calendar, so v2 is still live only while it beats v1.
- It uses the same two new packages as T-042 below.

## Unreleased — ask for the reset time after every reset (T-106) · 2026-12-23

**Changed**
- Surplus now sends its short Haiku message after every reset that leaves the reset time unknown, also when automatic runs
  are off or paused, in quiet hours, while you work, or when no task is ready (ADR 0040). The dashboard then keeps showing
  a reset time. It costs a little quota and starts the 5-hour window, so part of that window may be over when you come back.
- Still at most one an hour, never on an API-key login, and never when the free check already shows the reset time. New:
  nothing is sent while your 5-hour or weekly limit is at 100%, instead of from your weekly target on.
- It is on until you turn it off, on the dashboard ("Ask Claude for the reset time") or with `surplus reset-message off`.

## Unreleased — the forecast can use your calendar (T-042) · 2026-12-23

**Added**
- `surplus calendar url|test|status|off`: an optional ICS link (Google, Outlook, Nextcloud, …) that tells the v2 forecast when
  you are busy (ADR 0048). It is off until you set it, and Surplus only reads it.
  - The Forecast backtest card gets a "v2 + calendar" row. Surplus uses the calendar only where that row beats plain v2, and
    only while v2 is promoted and beats v1, as before. The first score comes a few minutes after you set the link.
  - Only busy times are kept, in memory. Titles, places and people are dropped, and the link is never logged or shown.
  - If the calendar cannot be read for a day, v2 does without it, and the card says why.
- Two new Python packages (`icalendar`, `recurring-ical-events`): run `make install` once.

## Unreleased — the end-of-week sweep can start earlier (T-102) · 2026-12-23

**Changed**
- When quiet hours or holiday mode leave agents less than 20 of the last 48 h before the weekly reset, they may start filling
  the week up to your target earlier: from the moment that gives them 20 open hours, at most 96 h before the reset (ADR 0047).
  Otherwise nothing changes. In simulations such weeks end 0.5 to 3 points fuller. The plan says when the sweep started early, and why.

## Unreleased — the backtest scores v2's live forecasts (T-090) · 2026-12-23

**Added**
- The Forecast backtest card has a "v2 as stored" row: how good the v2 forecasts were that Surplus made while v2 was live, over
  the last 4 weeks (ADR 0028). It appears after the first daily backtest (or *Run now*) once v2 has been live. It covers only that
  time, so whether v2 may be live is still decided by comparing v1 and v2 on the same slots.

## Unreleased — backend tests run in parallel (T-089) · 2026-12-23

**Changed**
- `make check` runs the backend tests with one worker per usable CPU (`pytest-xdist`), at most 8. In an agent container
  with 2 CPUs they take about 2.5 minutes instead of 4.7. No test was removed. The worker count follows the container's
  CPU limit, not the host's CPU count. `uv run pytest` and `make redteam` still run the tests one by one. Run
  `make install` once to get the new package.
- The log ingest speed test limits CPU time instead of elapsed time, so a busy computer cannot fail it.

## Unreleased — agents can run the browser tests · 2026-12-23

**Added**
- The runner image has the system libraries headless Chromium needs, so agents can check dashboard work with `make e2e`
  before you review it. The image grows by about 240 MB. Rebuild it with `make runner-image`.

**Fixed**
- Without Podman, the run panel says so instead of failing with an error (T-069).

## Unreleased — Insights: agent work per project and week (T-049) · 2026-12-23

**Added**
- An Insights page (`g n`; on a phone, from Projects) shows per project and week how many runs there were, what they spent
  in pp of the 5-hour window, the share you merged or discarded, and the spend per merged run, for the last 4 to 52 weeks
  (ADR 0046). *Table* shows every figure. The numbers come from `GET /api/insights?weeks=8`.
- A run that was continued, or that combined another run with newer work, adds its spend but is not a second merged run.

## Unreleased — Phase 6: the daily digest by e-mail (T-047) · 2026-12-23

**Added**
- A daily digest by e-mail (ADR 0044), with the same text as Telegram's. It is off until you run `surplus email setup` (mail
  server and login, kept in `secrets.env`) and `surplus email digest 08:00`.
  - Always encrypted, except to a mail server on this computer. The password is never logged or shown.
  - Sent once a day. Temporary failures are retried for 2 hours; a refused login is not retried until the next day or until
    you change the settings.
  - Outbound only: replies are not read.
- `surplus email setup|digest|test|status|off`.

## Unreleased — the live v2 forecast is stored (T-054) · 2026-12-23

**Added**
- While the v2 forecast model is live, Surplus stores what it forecast for the next 5 hours, at most once an hour per
  limit, next to v1's stored forecasts and for the same 8 weeks (ADR 0028). This makes it possible to check later how
  good the forecasts were that the plan really used. Nothing changes while v1 is live.

## Unreleased — run spend and the manual/agent split use the fitted cost model (T-010) · 2026-12-23

**Changed**
- A run's spend is estimated from the run's own tokens with the fitted 5-hour cost model. While that fit is low-confidence, the
  run gets its price-weighted share of how far the 5-hour reading rose. Your own Claude Code use and other runs at the same time
  no longer count as its spend (ADR 0045).
- "This week, by who used it" weighs tokens with the fitted weekly cost model once both the 5-hour and the weekly fit are
  trustworthy. Until then it uses price ratios for the whole week, as before.

## Unreleased — the plan knows your quiet hours (T-035) · 2026-12-23

**Changed**
- The plan no longer puts agent work into quiet hours or a holiday that blocks runs (ADR 0043). It moves that work to the
  hours in which agents may run, so less of the week is lost. In the simulator, with 18:00-08:00 closed, the week ended 5-7
  points fuller. Your own reserve and the hard stops are unchanged.
- The plan's timeline says which windows are closed and how many hours are left for agents until the weekly reset, and
  "Allowed now" shows 0 during quiet hours.

**Added**
- `surplus simulate --quiet-hours 'mon-sun 22-24; mon-sun 0-7'` shows what quiet hours cost.

## Unreleased — rate runs 👍/👎 (T-046) · 2026-12-23

**Added**
- Rate a run 👍 or 👎 on its run page, on the Review page or with the buttons under its report in Telegram (ADR 0026). A
  rating is only your opinion: it merges and discards nothing. You can change it, also after a merge or discard.
- Ratings are shown in a project's Runs tab, on the Review page, in `surplus runs list` and `show`, and in the daily digest.

**Changed**
- After a merge or discard, the Telegram report keeps its rating buttons.

## Unreleased — export your data (T-048) · 2026-12-23

**Added**
- `surplus export [folder]` writes your limit readings, the hourly manual/agent/invisible split of every recorded week, and
  your runs as CSV or JSON (ADR 0042). `GET /api/export` downloads the same files as a zip. Token counts, prompts, reports,
  task titles and secrets are left out. An earlier export is only replaced with `--force`.

## Unreleased — a banner when agents wait on you (T-043) · 2026-12-22

**Added**
- When automatic runs could start but have nothing to do because of you, the dashboard says so at the top: runs to
  review, tasks with open questions and proposed tasks, each with a link to where you act on it. `GET /api/control`
  carries the counts in `waiting`; it is empty while runs are off, paused, held back or working.
- The banner follows what you do: an answer, a review or an accepted proposal leaves it at once.

**Fixed**
- The generated API client was missing the types for deciding several proposals at once, so `make check` failed.

## Unreleased — ask how a project is going, with a chat history (T-076) · 2026-12-23

**Added**
- The chat can be about one project. Choose it at the top of the panel, or open the chat on the project's page. Claude then knows its
  goals, tasks, latest runs and their reports, what waits for your review and which questions are open, so you can ask "What is the
  progress so far?" (ADR 0041). Without a project it knows how each of them is doing.
- *History* lists your last 15 chats, to read or continue. They are kept in this browser only, and you can delete them.
- Answers link to the runs, reviews and backlogs they mention.

**Changed**
- The chat no longer opens by itself when you open or reload Surplus: only the Ask button, `g a`, the app's Ask shortcut or a tapped
  notification opens it. On a phone it no longer brings up the keyboard before you tap the question box.
- On another project's page the chat starts empty instead of continuing about the previous project.
- Reading another chat lets a running answer finish. *New chat* still stops the answer you are looking at.

**Fixed**
- An answer that was cut off by a restart of Surplus keeps the part that had arrived.

## Unreleased — ask Claude for the reset time after a reset (T-079) · 2026-12-23

**Added**
- After a reset Claude may report no new reset time until it gets a message, and automatic runs then waited for you. Surplus
  now sends one short Haiku message to get it (ADR 0040), only when automatic runs are on and a task is ready, at most once
  an hour. Turn it off on the dashboard ("Ask Claude for the reset time") or with `surplus reset-message off`.

## Unreleased — newer git in the agent container · 2026-12-23

**Fixed**
- The runner image is now based on Debian trixie (git 2.47), so the merge tests pass inside agent runs too. Rebuild it with
  `make runner-image`.

## Unreleased — the chat can list new tasks (T-078) · 2026-12-22

**Added**
- Ask the chat for a change, in Surplus or in one of your projects, and it drafts backlog tasks for it (ADR 0039). Tick the
  ones you want and add them with one click; agents then make the change. Tasks that are already in the backlog are marked
  and not added twice. The chat itself still cannot change code. Start a new chat to use this: an older conversation keeps
  its old instructions.

## Unreleased — accept or delete several proposals at once (T-075) · 2026-12-22

**Added**
- In the Backlog tab's *Proposals* list you can tick proposals, or *Select all*, and accept or delete them together. It is
  one edit of `backlog.md`: all of them or none. Deleting asks first and lists what goes.

**Changed**
- The checkbox in front of a proposal now selects it. To mark a proposal finished, use its new *Done* button.

## Unreleased — a shorter backlog: to do, proposals, done (T-072) · 2026-12-22

**Changed**
- The Backlog tab shows three separate lists (ADR 0038): *To do* (tasks waiting to run), *Proposals* (agents' suggestions
  to accept or delete) and *Done*. Each has a count and its own link. `backlog.md` keeps its format, and nothing is moved
  or deleted.
- The number on the Backlog tab counts only tasks waiting to run; proposals are no longer included.

## Unreleased — Merge solves what is in the way · 2026-12-22

**Changed**
- Uncommitted files no longer block a merge that leaves them alone. When your unsaved work is in the same place, Surplus
  offers to commit just those files first (ADR 0037).
- When newer work conflicts, Claude combines the two in the sandbox and Surplus merges once the tests pass. If the result is
  doubtful, or it is Surplus's own code, it waits in Review with the reason.
- A run can be merged while another branch is checked out.

**Fixed**
- A run cancelled right after it was queued stayed "queued".

## Unreleased — review work on your phone · 2026-12-22

**Added**
- A Review page made for the phone (ADR 0036): finished work per project with short reports, agents' questions,
  suggestions to tick, and a box to type or speak what should change. "Merge and send" does both in one go.
- Phones get a tab bar, larger buttons, and Review as the app's first screen. The chat has a microphone too.

**Fixed**
- A run whose branch you already merged can be closed while the project has uncommitted changes.
- A task text containing "— acceptance:" could make backlog.md unreadable; it is now refused or cleaned.

## Unreleased — an app on your phone, with notifications · 2026-12-22

**Added**
- Surplus can be installed as an app, and it notifies each device you turn on: runs to review, questions, failures and
  finished chat answers (ADR 0035). Notifications are end-to-end encrypted.
- The sign-in page accepts a pasted link or code, and the app shows a clear page when the PC cannot be reached.

**Changed**
- A chat answer keeps going when you close the page or lose the connection, and is there when you come back. Stop and
  New chat still end it.

**Fixed**
- A long source message no longer makes the dashboard and the chat wider than a phone's screen.
- Restarting Surplus no longer waits for open dashboards.

## Unreleased — the dashboard on your phone, over Tailscale · 2026-12-22

**Added**
- `surplus phone on|link|status|off` opens the dashboard to your own Tailscale devices and prints a sign-in QR code
  (ADR 0034). Surplus still listens on 127.0.0.1 only and is never public.

**Fixed**
- The Projects page no longer scrolls sideways on a narrow screen.

## Unreleased — v2 forecast connected to the promotion path · 2026-12-21

**Added**
- r14's contextual v2 model is now behind the promotion path (ADR 0031).
  - Once the daily backtest shows v2 winning over the last 4 weeks, you can promote it by hand.
  - While it keeps winning, it forecasts the next 5 hours of the plan.
- Backtests now record which slots they actually scored (migration 0009), so "covers the last 4 weeks" is
  checked against real data. Older backtest rows cannot qualify; the next daily run replaces them.

**Fixed**
- The backtest card's "(live)" marker now follows the model the plan actually uses. Before, it always
  showed v1.

## Unreleased — cache the v2 backtest between plans (T-039) · 2026-12-21

**Changed**
- The plan no longer fetches v2's backtest score twice on every computation (after every ingest tick and on
  every dashboard, Telegram and chat request). `PlanService.backtests` (`BacktestCache`) keeps the score per
  bucket and fetches it again when the collector stores a new backtest run (`Collector.backtest_version`),
  after 15 minutes (`BACKTEST_CACHE_TTL`), when the clock goes backwards, or when you change the forecast
  model by hand (`PUT /api/forecast/model` clears it). The gate still runs on every plan against the
  current time, so the 24-hour age limit is exact. A failed fetch is not cached. See ADR 0029, amendment.

## Unreleased — retention for stored forecasts (T-032) · 2026-12-22

**Changed**
- Stored forecasts older than 8 weeks are deleted once a day and at daemon start (ADR 0028, point 6). The
  backtest reads only the last 4 weeks, so its scores do not change. Backtest scores are kept.

## Unreleased — Cost-model fit history · 2026-12-22

**Added**
- A "Cost model history" card on the dashboard (T-029). For each bucket it charts every daily fit of the last
  90 days: R² against the 0.70 threshold, and the cost per million weighted tokens of each model family that was
  measured at least once. Low-confidence fits and price-ratio priors are drawn hollow. A line per bucket says how
  many fits were trusted and how far each cost moved between the first and the latest trusted fit. There is a
  table view with the reasons each fit gave, and the card updates when a new fit is stored.
- `GET /api/cost-model/history?days=90` (1-365) returns every stored fit per bucket, oldest first. It reads the
  existing `cost_model` table; there is no migration and no change to how the cost model is fitted or used.

## Unreleased — Phase 6: ntfy pushes · 2026-12-22

**Added**
- Optional ntfy pushes (ADR 0032). They are off until `NTFY_URL` is in `secrets.env` (`surplus ntfy url`).
  - They carry run reports, each open question with its options, and alerts: a project paused by the circuit
    breaker, a failed run, limit readings stale for 24 h (and when they are back), and idle agents waiting for
    you (at most every 6 hours).
  - They use the same texts as Telegram. They are one-way, with no buttons.
  - HTTPS only. The URL is never logged or printed, and send errors keep only the error type or HTTP status.
  - Setting, changing or removing the URL needs no restart.
- `surplus ntfy url|test|status|off`.

## Unreleased — the weekly cost filter, measured (T-028) · 2026-12-22

**Added**
- A cost-fit simulator (`simulator/cost_fit.py`, `surplus simulate-cost-fit`, ADR 0033). It feeds synthetic
  logs, whole-percent weekly readings and chat usage the logs cannot see into the production cost fit, with
  and without the invisible-usage filter (ADR 0027), and scores both against the known coefficients.
- Results: with 30% chat the plain weekly fit over-estimates spend by 24-33%. With the probe's surface
  breakdown the filter removes 35-54% of that (busy profiles), and 10-15% without it. It never dropped a
  clean window or went below the truth on average. With 15-min windows, whole-percent rounding keeps every
  weekly fit low-confidence (R² ≤ 0.13), filter or not. With 3-hour windows the fit is trustworthy, and the
  filter removes 74-85% of the error.

## Unreleased — Phase 6: Telegram on the phone · 2026-12-16

**Added**
- Forecast backtest card: a **Run now** button recomputes the v1/v2 backtest at once instead of waiting for
  the daily job (`POST /api/forecast/backtest/run`). It uses CPU only, no Claude quota. One backtest runs at a
  time (409 while the daily job or another click is computing) and a new one by hand waits 5 minutes after
  the last (429 with `Retry-After`). The Forecast model card and the plan refresh afterwards.
- A Telegram bot (ADR 0026). It uses long polling, so it needs no public URL or open port.
  - It sends run reports with Merge and Discard buttons. Both ask again; the confirmation works for 5 minutes.
  - It sends agent questions with their options as buttons. A text reply answers in your own words, into
    `decisions.md`.
  - It alerts you when the circuit breaker pauses a project, and when agents are idle only because runs wait
    for your review or tasks for your acceptance (at most every 6 hours).
  - Commands: `/status`, `/review`, `/proposals` (accept from the phone), `/inbox`, `/pause 3h`, `/resume`,
    `/unpair`.
  - Pairing uses a one-time code from the dashboard (Phone card) or `surplus telegram pair`. Only the paired
    chat and user are answered; anyone else is ignored and logged.
- The bot also has a clock:
  - an opt-in daily digest (`/digest 08:00`, `surplus telegram digest 08:00`);
  - a reminder for questions older than a day, at most once a day per project;
  - an alert when no limit reading came in for 24 hours.
- It reports failed runs. Replying "revise: …" to a run report adds a P1 task for the change.
- `surplus runs list [--waiting]|show N [--diff]|merge N|discard N`: review runs from the terminal, with the
  same checks as the dashboard (clean tree, right branch, a confirmation before discarding).
- `surplus telegram test` and "Send a test message" on the Phone card: one test message to the paired chat, or
  the reason why not (no token, not paired, Telegram unreachable, or Telegram's own refusal).
- `surplus telegram token|pair|unpair|status|digest`. The token is typed hidden and stored only in
  `secrets.env`.
- A Cost model card on the dashboard (T-027). For each bucket it shows the R² against the 0.70 threshold, how
  many windows the fit used and how many it left out for invisible usage (ADR 0027), each reason the fit gave,
  what a low-confidence flag changes, and the coefficients (% per million input-token equivalents, fit or
  prior). `GET /api/cost-model` gains `dropped_windows`. It is read back from the stored reasons, so it needs
  no schema change and works for fits stored before this change.

**Changed**
- "nothing to run" now counts why: tasks waiting for your review, for an answer, proposed tasks to accept,
  tasks too large for the room. Before, it named only the first task it skipped, and never mentioned
  proposals, which is why idle agents looked like a planning problem.

## Unreleased — Forecast fixes and forecast risk · 2026-12-16

**Fixed**
- Your own use was over-counted (ADR 0025).
  - Cost-model estimates between two readings could add up to more than the bucket rose.
  - An unexplained rise during an agent run counted entirely as yours.
  - A heavy week could read as more than 100%. The forecast then left agents nothing for the whole next week.
  - Your share now never exceeds the rise. During agent runs, the unexplained rest is split by the
    estimates.
- The 5-hour → weekly conversion is now measured from paired readings instead of assumed (the prior is
  0.2). On a real account the prior overstated how far each 5-hour window can move the week by almost half. The log
  backfill uses the measured value too.
- Readings are whole percents and often only seconds apart. Pairs are now merged until the bucket moves a
  whole point, so a 0-point pair no longer drops your events and hands the next step to agents. Float noise
  from stream readings (28.999…) no longer splits pairs.
- A run that the plan-room stop catches before its container starts now ends as budget-exhausted, not
  failed. Before, such stops could trip the 3-failures circuit breaker and pause the project.
- Plan-room stops wait for fresh reset times. A start refused only because another run started in between
  no longer puts the task in a 30-minute back-off.
- Help chat: answers never load remote images (they show as text), and the chat CLI never inherits
  `ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN` or `CLAUDE_CODE_OAUTH_TOKEN`.

**Added**
- `surplus forecast cautious|balanced|aggressive` sets which of your past weeks the plan expects. It is the
  busiest week (default), the 75th percentile or the median, and the trend check uses the same choice.
- The plan says when the 5-hour windows left cannot take the week's room, and how much will go unused.
- Stress profile `deadline-weeks` (`surplus simulate --profile deadline-weeks`). It shows the risk of a
  looser forecast in a week with a late deadline, and is not held to 0 incidents.

## Unreleased — Runs while you work, parallel runs · 2026-12-08

**Added**
- **Keep running while I work** (ADR 0024), off by default: `surplus while-active on|off`,
  `POST /api/control/while-active`, and a checkbox under Agent runs.
  - When on, the kill switch no longer stops automatic runs, and runs may start while you are active.
  - The plan keeps the normal reserve for the current window and still sets aside your forecast use.
- **Runs at once** (ADR 0024), 1–4 with 1 as the default: `surplus parallel N`,
  `POST /api/control/parallel`, and a select under Agent runs.
  - Parallel runs share one budget: each new automatic run gets current usage + `allowed_now` as its hard
    stop, and its share of `allowed_now` as the room its task must fit.
  - A task never runs twice at once.
- New guard rail: while automatic runs work, the dispatcher re-plans every tick and stops them when the plan
  has no room left. This also closes the gap where a run that outlived a 5-hour reset kept its old hard stop.
- `surplus simulate --target --parallel --while-active`. The simulator models parallel runs with absolute
  hard stops, and its summary counts plan stops.

**Changed**
- At weekly target 100, the end-of-week reserve shrinks to 0.20 of itself instead of 0.15. This keeps the
  simulator at 0 incidents with parallel runs and costs about 0.5 pp of the week.

## Unreleased — Help chat · 2026-11-28

**Added**
- Help chat (ADR 0023): an **Ask** button (`g a`) opens a panel on the right where you ask Claude how Surplus
  works. Claude reads the repository (code, plan, ADRs, changelog) and every project's `.surplus/` files, and
  each question carries the live state: limits, plan, pause and automatic runs, projects, and the page you
  are on.
  - Read-only by construction: the host CLI runs with `--tools Read,Glob,Grep --restricted
    --permission-prompts none`, so it cannot run commands or change files. The question goes in on stdin.
  - Claude can draft a project's description or goals as a proposal block. You review the text or the
    changes and click Apply; Undo restores the previous text. Descriptions use the new
    `PUT /api/projects/{id}/description`, which keeps project.md's front matter (the settings) unchanged.
  - Answers stream as NDJSON from `POST /api/chat`; Stop or closing the panel kills the CLI. Model choice
    Haiku / Sonnet (default) / Opus. The conversation is kept in the browser and resumed with `--resume`.
- Tests: stream parsing on a recorded CLI stream, the read-only flags, context, API with a FakeClaude (stdin,
  resume, validation, CSRF, timeout, one turn at a time, disconnect), description writes, vitest for the
  reducer, proposals and diff, and a Playwright test (ask → Apply → file on disk → Undo).

## Unreleased — weekly cost fit without invisible usage · 2026-12-01

**Changed**
- The weekly cost fit leaves out windows whose bucket rose more than the logged tokens explain (ADR 0027,
  T-012). A window is dropped when the probe's surface breakdown shows chat/other usage in it. It is also
  dropped when its rise exceeds the fit's prediction by more than max(1 pp, 50%), unless more than half
  the windows look like that. What was dropped is listed in the fit's reasons. The 5-hour fit is unchanged.
## Unreleased — stored forecasts and the v2 backtest (T-015) · 2026-12-02

**Added**
- Stored forecasts (ADR 0028): every hourly forecast fit stores its next 5 hours per slot (P50, P90, basis)
  in `forecast_fit` / `forecast` (migration 0008).
- v2 contextual forecast (`predictor/contextual.py`, plan §6.2): numpy gradient-boosted quantile regression
  over time of day, weekday, lead, recent usage (1/4/24 h) and this week against past weeks. No new
  dependency. It is evaluated only: the plan keeps using v1.
- Backtest (`predictor/backtest.py`): v1 against v2 with hourly origins over the last 4 weeks, 5 hours
  ahead, with no look-ahead. It reports the pinball loss at P50 and P90, plus the loss of the forecasts that
  were actually stored. It runs once a day in the collector and its scores are stored
  (`forecast_backtest`). The report is at `GET /api/forecast/backtest` and on a "Forecast backtest"
  dashboard card.
## Unreleased — promotion path for the v2 forecast · 2026-12-16

**Added**
- Promotion path for v2 in the near-term plan (ADR 0029, plan §6.2):
  - A pure gate (`predictor/promotion.py`): a fresh (≤ 24 h) backtest over the last 4 weeks, at least 500
    scored slots, and a v2 pinball loss strictly below v1's.
  - Promotion is by hand only: the Forecast model card, or `PUT /api/forecast/model`. Both refuse unless
    v2 wins the 5-hour backtest. `surplus forecast-model` shows the choice, and `surplus forecast-model v1` goes
    back.
  - The plan checks the gate again every time. A promoted v2 replaces only the next 5 h of each bucket's
    forecast, and only when it is complete and valid. Otherwise v1 is used, with the reason in `/api/plan`
    (`near_term`) and the timeline.
  - The v2 model plugs in through `ContextualForecaster`. Without one (as on this branch) v1 stays live.
- Tests: gate cases, the splice (hypothesis: the slot grid and the rest of the week never change), the plan
  service with a fake v2, the API (409 before it wins, promote, fall back, demote), the CLI, and vitest for
  the card.
## Unreleased — Quiet hours and holiday mode · 2026-12-08

**Added**
- Quiet hours and holiday mode for automatic runs (plan §7.3, ADR 0030). Quiet hours (`surplus quiet
  'mon-sun 22-24; mon-sun 0-7'`, `PUT /api/control/quiet-hours`) block automatic starts and wrap up running
  automatic runs. Holiday mode (`surplus holiday 2026-12-20 2027-01-03 [--allow-runs]`,
  `PUT|DELETE /api/control/holiday`) either blocks automatic runs for the whole range or lets them run at any
  hour, quiet hours included. Manual runs are never affected. The dashboard shows the state in the "Agent
  runs" headline and has a card to set both.

## Unreleased — Phase 5: task selection and automatic runs · 2026-11-26

**Added**
- Task selection (`optimizer/selection.py`, plan §7.4, ADR 0016): answered questions first, then project
  priority, task priority and backlog order. Size fit (S 5 / M 15 / L 30 pp), with split mode for a large task
  in a small slot. A work-conserving 7-day fair share per project. Hypothesis: a project stays within its cap
  plus one run.
- Automatic runs (ADR 0017), **off by default**: `surplus auto on|off`, `POST /api/control/auto` and a switch
  on the dashboard. On each loop tick, when every guard rail allows it, the dispatcher selects a task and
  starts it with `trigger=auto` and a hard stop of current usage + `allowed_now`. A split-mode prompt asks
  for smaller tasks instead of changes. A refused start backs off for 30 minutes. Migration 0007 adds
  `run.mode`; the run page shows who started a run and its mode.
- Kill switch (ADR 0038, T-022): asking Claude a question while an agent works no longer stops the agent.
  User activity holds back new automatic runs, and running ones keep to their absolute hard stops, which
  leave the user's forecast and reserve free. Only with stale readings do automatic runs still wrap up. The
  simulator lets runs continue through activity and stays at 0 incidents.
- Tests: opt-in, guard rails, budget, split mode, back-off, and a minute-by-minute fake-clock day (start, kill
  switch, no start while active, restart when idle).
- Inbox (ADR 0018): the open questions from run reports across projects (`GET /api/inbox`, an Inbox page with
  a count in the navigation, `g i`). Answer with an option, free text or Skip. The answer is appended to the
  project's `decisions.md` with a `T-xxx · rN Qn` reference; hand-written entries count too. The next run's
  prompt contains it, and the run page shows the exact prompt (`GET /api/runs/{id}/prompt`). Automatic runs
  wait for open questions and prefer freshly answered tasks.
- `surplus install` / `uninstall` (ADR 0019): a systemd user service bound to 127.0.0.1 with no secrets in the
  unit, `--dry-run` to preview it, a refusal when the port is taken, and a `service` check in
  `surplus doctor`. Under the service, `serve` keeps the sign-in token out of the journal; `surplus link`
  prints it on demand.
- `surplus app` (ADR 0020): the dashboard in its own window (Chromium app mode, own profile) with an
  app-menu launcher and icon (`surplus app --install`; `surplus install` adds it too). It signs in with a
  one-time 60-second code from `POST /api/auth/code`, so the API token never appears on a command line.
  It starts the service when it is down. The dashboard has a favicon. The window size is always passed
  explicitly and fits the smallest screen (GNOME opens it under the mouse pointer).
- Weekly target (ADR 0021): `surplus target 50-100`, `PUT /api/preferences/weekly-target` and a dashboard
  card. Above 90, agents may fill the week up to the target in the last 48 h before the weekly reset, and
  the reserve shrinks to 15% of itself. Automatic runs get a weekly hard stop of weekly used plus the
  planned surplus. Simulator with target 100: 98% light, 97% irregular, 0 incidents (also in `make check`).
- Forecast from history (ADR 0022):
  - Slots without readings are filled from the Claude Code logs, with a trustworthy cost model. That
    can give weeks of history on day one instead of a cold start; estimated days count half for confidence.
  - The weekly need after the next 5 h comes from whole past weeks (`predictor/span.py`) instead of
    summed per-slot P90s.
  - The trend also compares against past weeks.
  - On a real install the predicted need dropped from several times the week to well below 100%. Simulator:
    0 incidents.

**Phase 5 status:** all features are built. The DoD also needs a week of real unattended running: turn on
automatic runs (`surplus auto on`) and install the service.

## Unreleased — working hours and the plan §16 answers · 2026-11-26

**Added**
- Working-hours template (ADR 0015): `surplus hours "mon-fri 09:00-18:00"`, `GET/PUT /api/preferences` and a
  dashboard card. During cold start, the predictor stays fully conservative inside working hours and stops
  assuming the worst outside them. A changed template refits at once. The simulator has a cold-start
  regression test with a right and a wrong template.
- ADR 0015 records the user's answers to plan §16: the project's own model for automatic runs, Telegram as
  the phone channel (Phase 6), and no system packages in agent containers.

## Unreleased — Phase 4 done: confidence, activity, planner, simulator, guard rails, timeline · 2026-11-26

**Added**
- Forecast confidence (`predictor/confidence.py`): history × cost-model fit × reading freshness, each 0-1,
  with reasons. Activity detector (`predictor/activity.py`): a manual session event in the last 10 min, or an
  unexplained rise ≥ 1 pp in the last 30 min, means the user is active.
- Per-slot user usage from readings and logs (`predictor/observations.py`, ADR 0011), wired into the collector
  (`user_observations`, `forecast_model` refitted hourly over 8 weeks, `activity`). `SURPLUS_TZ` sets the time
  zone of the hour-of-week slots (default: the system's).
- Budget and window planner (`optimizer/budget.py`, `optimizer/planner.py`, plan §7.1-7.2, ADR 0012): weekly
  surplus with a confidence-scaled reserve and the end-of-week sweep, per-window capacity under the hard stops,
  windows projected from the reported resets, a back-loaded water-filling spread, reset-drift detection, and a
  weekly trend correction when the user is busier than forecast. Hypothesis: no plan exceeds a limit under P90
  user usage.
- Simulator (`surplus simulate --profile light|heavy-weekday|irregular|all --weeks N`, ADR 0013): the real
  predictor, planner and guard rails with a fake runner. 0 user-blocked incidents on all profiles and a
  light-then-heavy switch; utilisation light 90%, heavy-weekday 83%, irregular 88%. Runs in CI.
- Guard rails (`optimizer/guard_rails.py`, `surplus/dispatcher.py`, plan §7.3, ADR 0014): the kill switch
  wraps up automatic runs on the tick after manual activity (≤ 60 s); a global pause
  (`surplus pause 4h|until-resume`, `surplus resume`, `/api/control`, dashboard card) stops all runs and blocks
  starts; a circuit breaker sets a project to `paused` after 3 failed runs in a row. Runs record their
  `trigger` (manual/auto, migration 0006); `paused` and `user_active` are continuable stop reasons.
- Live plan (`surplus/planning.py`, `GET /api/plan`): the planner's inputs from the store (reported resets,
  forecasts, confidence, activity, weekly trend against the week-start forecast, the 5-hour → weekly conversion
  from both cost models or the prior), with every decision logged and reset drift re-synced.
- Plan timeline on the dashboard: one bar per 5-hour window until the weekly reset (your P90 forecast and the
  agents' planned share, hard stop line), allowed-now / weekly surplus / confidence / conversion stats, the
  reason for every window in the tooltip and a table view, and "why these numbers".

**Changed**
- The dashboard's "Next planned run" placeholder is now the "Agent runs" control card.

**Phase 4 DoD:** simulator 0 incidents across 3 profiles × 4 weeks with ≥ 75% utilisation on the light profile;
the kill switch acts within 60 s; the plan timeline is on the dashboard (vitest + Playwright). Phase 4 is done.

## Unreleased — Phase 4: seasonal baseline predictor · 2026-11-26

**Added**
- Seasonal quantile baseline (plan §6.1, ADR 0010): pure `surplus/predictor/baseline.py` fits P50/P90 of
  manual % per 15-min hour-of-week slot (local time zone) from per-slot observations, with a 3-week half-life
  decay, neighbour pooling (±1 slot at weight 0.25, wrapping around the week) and weighted empirical quantiles.
  Cold start (< 2 weeks of observed slots, or a slot with < 2 observations): P90 = the max of comparable
  time-of-day slots on any day, never below an optional working-hours template; with no comparable data the
  whole-window no-data prior applies, which leaves agents nothing. `SeasonalBaseline.forecast(start, end)`
  returns per-slot forecasts with their basis (`history`, `cold_start`, `template`, `no_data`).
- Unit tests for decay, smoothing, quantiles, time zones, cold start, template, gaps, and a hypothesis
  property (0 ≤ P50 ≤ P90 ≤ the highest observed value or prior).

## Unreleased — Phase 4: cost model · 2026-11-25

**Added**
- Cost model (plan §5.3, ADR 0009): pure `surplus/predictor/cost_model.py` builds fit windows from consecutive
  readings of a bucket plus the tokens logged in between, fits percent-per-weighted-token per model family with
  NNLS on price-ratio token weights, computes R² and flags fits with R² < 0.7 or < 8 windows as low confidence.
  Families without a positive fit fall back to the scaled price-ratio prior (never "free").
- `cost_model` table (migration `0005`) storing each fit's coefficients, weights, R², window counts and
  flag; the collector refits nightly on the last 28 days (`Collector.refit_cost_models`).
- Tests recover known coefficients from synthetic data (noise-free, noisy, and end-to-end from simulated
  readings and events); NNLS is checked against brute force.

## Unreleased — per-project runner settings and "ask to continue" · 2026-11-25

**Added**
- Per-project runner settings in `project.md` (ADR 0008): `effort` (→ `claude --effort`), `max_turns`,
  `run_timeout_minutes`, `max_five_hour_pct`, `max_weekly_pct`; editable in the Settings tab; the Run panel
  shows the effort and the project's hard stop. Runs store the limits they started with (migration `0004`).
- A run stopped by its hard stop, turn limit or time limit asks for permission to continue. "Allow and
  continue to N%" starts a continuation that resumes the same session on the same branch (fast-forward only);
  `POST /api/runs/{id}/continue`. Never automatic.
- Surplus registered as its own project (priority 1, Opus, high effort, 90% stop), with the Phase 4 backlog.
- Runner image: Node 22 LTS and uv-managed Python 3.12/3.13, so projects like Surplus itself can be verified.

## Phase 3 — Runner and sandbox · 2026-11-25

**Added**
- Phase 0 gate: spikes 3–4 completed (`docs/spikes/03-04-container-and-sandbox.md`): setup-token auth works in a
  rootless container; nested bubblewrap does not (ADR 0003 accepted); Podman's default network reaches the LAN.
- Runner image `runner-image/Containerfile` (Debian slim, git, Python, Node, uv, build tools; 730 MB), built with
  `surplus runner build` / `make runner-image`. The host's CLI binary is mounted read-only (ADR 0006).
- Isolation (`runner/container.py`): rootless Podman, agent = host uid via `--userns=keep-id` (never root),
  read-only root fs, tmpfs `/tmp` and home, `--cap-drop=all`, `no-new-privileges`, `--init`, memory/CPU/pids caps,
  self-ending lifetime; mounts: the run clone, a per-run Claude config dir and the CLI binary only.
- Network (ADR 0005): internal `surplus-agents` network + `surplus-egress` proxy (stdlib, `runner/egress_proxy.py`)
  that allows ports 80/443 to public addresses only, checks the resolved address (no DNS rebinding), refuses
  RFC1918/CGNAT/link-local/loopback/metadata/6to4/NAT64 and the host's own global addresses, logs every decision.
  Optional host allowlist `SURPLUS_EGRESS_ALLOW` (ADR 0007).
- Runs in a disposable clone (ADR 0006), git bundle snapshot first, branch `surplus/T-xxx-slug`, leftovers committed
  inside the container, branch fetched back; merge/discard from the UI only (agents never push or merge).
- Prompt composition (`runner/prompt.py`, Jinja templates in `runner/prompts/`): project, goals, task, related
  decisions, last 3 run summaries; run rules via `--append-system-prompt`.
- Stream parsing (`runner/stream.py`) → live log (SSE `run.log`), `rate_limit_event` → stored readings and a live
  hard stop (5-hour ≥ 85% or weekly ≥ 90% → the agent is asked to wrap up; work is still verified and reported).
- Verification: the project's `test_command` runs in the same container; the task is ticked off only if it passes.
- Report schema (`runner/report.py`): validated JSON, one cheap repair turn (`--resume`, Haiku, 1 turn, no tools),
  else a fallback from the branch. `.surplus/runs/<stamp>-rN.md`; suggestions appended as `proposed` tasks.
- State machine (`runner/state.py`) persisted in the new `run` table (migration `0003`); restart recovery marks
  interrupted runs and saves their branch; orphan containers of this instance are removed.
- Agent usage is ingested from each run's own session log with `is_agent`, `run_id` and `project_id`.
- API: `/api/runs` (list, detail, log, diff, preflight, start, stop, cancel, merge, discard); `/api/system` reports
  image and token presence (never the value). `surplus doctor` checks the runner.
- UI: "Run" on open backlog tasks (preflight, model, turns, remaining budget), project Runs tab, run detail page
  (live log, facts, report, test output, diff, Stop and report / Cancel / Merge / Discard).
- New projects created by Surplus get an empty first commit and a local `.surplus/` exclude.
- Tests: 181 backend (FakeRuntime end-to-end runs with real git), 7 vitest, 9 Playwright; red-team suites:
  `make redteam` (16 checks against real Podman, no quota) and `make redteam-agent` (real Haiku agent).

**DoD check**
- Red-team: the agent is instructed to write `/etc` (read-only fs), `~/` (path does not exist), reach
  the router's address (refused by the proxy) and read `~/.ssh` (absent) → all fail, verified on the host; an internet
  fetch succeeds (example.com 200): ✅ `make redteam-agent`, plus 16 deterministic checks in `make redteam`.
- Manual run on a toy project (`toy-calc`, Haiku, 8 turns, ~1 pp of the 5-hour window): branch
  `surplus/T-001-…` with 1 commit, Surplus's own test run passed (10 tests), valid agent report, task ticked,
  2 suggestions proposed; merged from the API afterwards: ✅

**Decisions / deviations**
- ADR 0006: disposable clone instead of worktree/branch-in-place; host CLI mounted instead of baked in.
- ADR 0007: the token is readable by code inside the container (residual risk); optional egress allowlist.
- Claude Code's own sandbox stays off inside the container (ADR 0003); `bypassPermissions` only inside it.
- Prompt templates live in the package (`backend/surplus/runner/prompts/`) instead of a top-level `prompts/`.
- Answering agent questions from the UI is left to Phase 5 (questions are shown and written to the run report).

## Phase 2 — Projects and UI · 2026-11-25

**Added**
- Strict Markdown parsers/serialisers with byte-identical round trips (unit + hypothesis property tests):
  - `project.md` front matter: flat `key: value  # comment`; edits replace only the value, so comments and
    alignment survive (no YAML library, so nothing is reformatted).
  - `backlog.md`: `- [ ] T-007 (P1, ~S, proposed) Title — acceptance: …`, notes as indented lines; any malformed
    task line is an error with its line number (never silently dropped).
  - `goals.md` (sections + acceptance bullets) and `decisions.md` (append-only, enforced on write).
- Project files: atomic writes (temp + rename), every write guarded by the hash the editor started from
  (409 on conflict, never a silent overwrite); path safety checks refuse system, home and dot-config folders
  and Surplus's own data.
- Registry: discovers `<projects root>/*/.surplus/project.md` plus explicitly registered folders, indexes
  `project` and `task` tables (migration `0002`), marks vanished folders as missing.
- File watcher (`watchfiles`, 200 ms debounce; `SURPLUS_WATCH_POLL=1` forces polling) → `project.changed` SSE.
- API: list/create/detail, whole-file edits, settings, backlog add/update/delete/reorder, acceptance-criteria
  assistant (one user-triggered Haiku call; its session is logged by the CLI, so the collector counts it), system check.
- UI: router + nav + keyboard shortcuts (`g d`, `g p`, `n p`); Projects cards; Project detail with Overview
  (rendered project.md), Goals (editor), Backlog (drag or ↑/↓ to reorder, done, accept proposed, delete, add,
  or edit as text), Decisions, Runs (placeholder), Settings; 5-step new-project wizard with container check.
- Tests: 112 backend, 5 vitest, 8 Playwright.

**DoD check**
- Create a project in the UI → files on disk are correct: ✅ (`e2e/projects.spec.ts`, `test_projects_api.py`).
- Edit in an external editor → the UI updates within 2 s: ✅ (`e2e/projects.spec.ts` asserts ≤ 2 s in a real browser;
  `test_projects.py` asserts the SSE event arrives within 2 s).

**Decisions**
- Default projects root `~/surplus-projects` (`SURPLUS_PROJECTS_ROOT` overrides) until open question §16.2 is answered.
- Rendered Markdown headings are shifted down one level so each page keeps a single `<h1>`.

## Phase 1 — Skeleton and collector · 2026-11-25

**Added**
- Repo scaffold: `uv` project (FastAPI, SQLAlchemy 2 + Alembic, Typer, structlog), Vite/React/TS frontend,
  `Makefile` (`make check` = ruff + format + mypy --strict + tsc --strict + pytest + vitest), `CLAUDE.md`.
- SQLite (WAL) schema with migration `0001`: `usage_event`, `limit_reading`, `surface_reading`, `ingest_cursor`,
  `source_status`, `setting`.
- JSONL ingestion: incremental (inode + byte offset), exactly-once by global `message.id` (ADR 0001), ignores partial
  last lines and unknown line types. Several weeks of real history (about 500 MB) ingest in 5.6 s; a re-run adds 0 rows.
- Percent sources: zero-quota `get_usage` probe (primary, ADR 0002), `rate_limit_event` parser (for Phase 3 runs),
  opt-in status-line spooler (`surplus statusline spool|install`), manual calibration (`POST /api/limits/manual`).
- Reset Watcher scheduling: probe every 15 min and 3 min after each expected reset; reset-shift detection (> 5 min);
  "resets stale > 1 h" flag that will pause runs.
- Manual / agent / invisible split from the probe's weekly per-surface breakdown.
- API: `/api/status`, `/api/usage/week`, `/api/probe`, `/api/events` (SSE); loopback-only, Host check (DNS rebinding),
  HttpOnly session cookie + double-submit CSRF, bearer token for the CLI.
- `surplus doctor`: CLI, auth + limits probe, Podman, log dir, percent freshness, channels.
- Dashboard: gauges with reset countdowns, cumulative stacked weekly chart with table view, split card, sources, manual
  calibration; dark-first with selected light steps; live updates over SSE.
- Tests: 55 backend (contract tests on recorded CLI fixtures, FakeClaude probe tests, hypothesis property test),
  3 vitest, 4 Playwright smoke tests (`make e2e`, isolated backend + FakeClaude).

**DoD check**
- Real history ingested idempotently: ✅
- Gauges vs `/usage`: the gauges show the CLI's own `get_usage` numbers, so they match by construction (±0 pp).
  Please confirm once against claude.ai → Settings → Usage.

**Deviations from the plan**
- React 19 instead of 18; hand-written shadcn-style components instead of the shadcn CLI (fewer deps).
- New table `surface_reading` (weekly per-surface breakdown; not in plan §4.2).
- Cost-model fitting (§5.3) is left for Phase 4, where the plan schedules it; Phase 1 splits with the price-ratio prior.

## Phase 0 — Spikes · 2026-11-25
- Findings in `docs/spikes/`, decisions in ADRs 0001–0004. Spikes 3–4 blocked on Podman + `claude setup-token`.
