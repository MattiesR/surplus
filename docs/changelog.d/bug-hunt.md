## Unreleased — full disk, stale notices, missing log lines · 2026-12-27

**Added**
- No run starts while less than 5 GB of disk space is left; the reason says so. A full disk made runs fail and cut off a log before.

**Fixed**
- "Paused after 3 failed runs" stayed on the dashboard after you set the project active again, until Surplus restarted.
- What Surplus logs after a run has ended (merged, discarded, merge problems) now shows up at once on an open run page. The numbering of the
  log started again at 1, so the page took those lines for old ones.

**Changed**
- The Review page loads faster: finding which run combines which used a database query per run.
