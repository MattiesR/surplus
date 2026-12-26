## Unreleased — a second try for a run's copy, and less disk space · 2026-12-27

**Changed**
- When making a run's copy of the project breaks off halfway, Surplus tries once more before the run fails.
- Installed packages in the copies of failed and cancelled runs are deleted in the next daily cleanup, not after 7 days. The work itself still
  stays 7 days (ADR 0062).
