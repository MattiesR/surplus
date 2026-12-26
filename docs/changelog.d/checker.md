## Unreleased — a second agent checks finished work · 2026-12-26

**Added**
- Project settings have *Check finished work with a second agent* (`check_runs` in `project.md`), off by default. A new agent tries every
  acceptance point, fixes small mistakes in its own commits, and does not see what the first agent said about its work.
- Review and the run page show the verdict (Ready, Needs you or Not checked), with proof per point, what was fixed and what the check cost.
