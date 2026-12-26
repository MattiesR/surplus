## Unreleased — the desktop window can show the Surplus icon · 2026-12-26

**Fixed**
- On Wayland, the window of `surplus app` did not belong to the Surplus launcher in the dock. With Google Chrome or a Chromium that is
  not a snap, the launcher now carries the name that the browser gives the window.

**Known**
- With a snap browser, such as Ubuntu's Chromium, GNOME always shows that browser's icon. Install Google Chrome from its `.deb` to get
  the Surplus icon; `surplus app` then uses it by itself.

Run `surplus app --install` once, then close the Surplus window and open it again.
