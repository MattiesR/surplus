## Unreleased — forecast and chat fixes · 2026-12-27

**Fixed**
- The better forecast model (v2) dropped out for a few minutes every day, because its score was renewed only once it was too old. It is now
  renewed every 23 hours. It also no longer drops out of a plan that is made just as a new quarter of an hour begins.
- The chat got the plan's window times and the end of a pause in UTC, without saying so, and could tell you the wrong hour. They are now in
  your time zone.
- A chat answer that broke off with an error after some text looked complete. It now says what went wrong, and a draft in it cannot be applied.
