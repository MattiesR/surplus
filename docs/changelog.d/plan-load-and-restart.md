## Unreleased — faster pages, and calmer restarts · 2026-12-26

**Fixed**
- Several open pages each made Surplus compute the whole plan at the same time. That took up to ten times as long, and once ended in a database error.
  Plans are now made one at a time, pages that ask together share one, and the usage history is only read again when there is something new:
  most plans take 0.05 s instead of 0.8 s.
- A chat message no longer freezes the other pages while its plan is computed.
- Review and the run's page say why a merge cannot go on, for example because Surplus is paused.
- When Surplus restarts itself, open pages no longer hold it up for 5 seconds and leave an error in the log, and it no longer reports
  a restart that works as failed.
- Changes now reach open pages at once. Those noticed by a background thread, such as a file you edit yourself, could wait until something else
  happened (T-071).
- An edit in your own editor is no longer missed when it is made just after a project was added.
