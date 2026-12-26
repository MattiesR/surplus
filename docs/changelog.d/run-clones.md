## Unreleased — finished runs no longer fill the disk · 2026-12-26

**Fixed**
- A run deletes its copy of the project (often 500 MB) as soon as its work is saved in your project. It used to stay until you merged or
  discarded the run. Copies of failed and cancelled runs go after 7 days.
- When Surplus stops in the middle of a continued run, the new commits of that run are now saved in your project.

**Changed**
- Files that git ignores, such as data an agent downloaded, are gone when its run ends.
