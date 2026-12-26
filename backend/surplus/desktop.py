"""`surplus app`: the dashboard in its own desktop window, plus an app-menu launcher (ADR 0020).

The server keeps running in the background (it has to, to record usage); this only gives it a window. The
window is a Chromium-family browser in app mode (no tabs, no address bar) with its own profile, so its sign-in
cookie is separate from your normal browsing. It signs in with a one-time code (`LoginCodes`), never with the
API token on a command line, where other local users could read it in `ps`.

Without a Chromium-family browser it falls back to a tab in your default browser.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import shlex
import shutil
import subprocess
import webbrowser
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

import httpx

ICON = Path(__file__).resolve().parent / "icon.svg"
DESKTOP_FILE = "surplus.desktop"
# On Wayland, Chromium ignores --class and names an app window after its URL's host and path, here /auth.
# The launcher must carry that same name, or the dock shows the browser's icon; on X11, --class sets it.
# A snap browser keeps its own icon anyway: GNOME recognises a snap before it looks at the name.
WM_CLASS = "chrome-127.0.0.1__auth-Default"
CANDIDATES = (
    "google-chrome-stable",
    "google-chrome",
    "chromium",
    "chromium-browser",
    "brave-browser",
    "microsoft-edge",
    "vivaldi",
)


def data_home(env: Mapping[str, str] | None = None) -> Path:
    env = os.environ if env is None else env
    return Path(env.get("XDG_DATA_HOME") or str(Path.home() / ".local/share"))


def launcher_paths(env: Mapping[str, str] | None = None) -> tuple[Path, Path]:
    """(desktop entry, icon) under XDG_DATA_HOME."""
    base = data_home(env)
    return base / "applications" / DESKTOP_FILE, base / "icons/hicolor/scalable/apps/surplus.svg"


def render_desktop_entry(exe: Path, port: int = 8765) -> str:
    """The app-menu entry (pure). StartupWMClass ties the window to this icon in the dock."""
    exec_line = f"{shlex.quote(str(exe))} app" + (f" --port {port}" if port != 8765 else "")
    return "\n".join(
        [
            "[Desktop Entry]",
            "Type=Application",
            "Name=Surplus",
            "Comment=Put unused Claude subscription capacity to work",
            f"Exec={exec_line}",
            "Icon=surplus",
            "Terminal=false",
            "Categories=Utility;",
            f"StartupWMClass={WM_CLASS}",
            "StartupNotify=true",
            "",
        ]
    )


def install_launcher(exe: Path, port: int = 8765, env: Mapping[str, str] | None = None) -> Path:
    entry, icon = launcher_paths(env)
    entry.parent.mkdir(parents=True, exist_ok=True)
    icon.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(ICON, icon)
    entry.write_text(render_desktop_entry(exe, port), encoding="utf-8")
    entry.chmod(0o644)
    caches = (
        ["update-desktop-database", str(entry.parent)],
        ["gtk-update-icon-cache", "-q", "-t", str(icon.parents[2])],
    )
    for cmd in caches:  # best effort: GNOME also notices the new files by itself
        if shutil.which(cmd[0]):
            with contextlib.suppress(OSError, subprocess.SubprocessError):
                subprocess.run(cmd, capture_output=True, timeout=30, check=False)
    return entry


def remove_launcher(env: Mapping[str, str] | None = None) -> list[Path]:
    removed = []
    for path in launcher_paths(env):
        if path.exists():
            path.unlink()
            removed.append(path)
    return removed


@dataclass(frozen=True)
class Browser:
    path: Path
    snap: bool


def _is_snap(path: Path) -> bool:
    if str(path).startswith("/snap/") or str(path.resolve()).startswith("/snap/"):
        return True
    try:  # Ubuntu's /usr/bin/chromium-browser is a shell wrapper around the snap
        head = path.read_bytes()[:2048]
    except OSError:
        return False
    return head.startswith(b"#!") and b"/snap/bin/" in head


def find_browser(env: Mapping[str, str] | None = None) -> Browser | None:
    """A Chromium-family browser (they have an app mode); SURPLUS_APP_BROWSER overrides the search."""
    env = os.environ if env is None else env
    names = [env["SURPLUS_APP_BROWSER"]] if env.get("SURPLUS_APP_BROWSER") else list(CANDIDATES)
    for name in names:
        found = shutil.which(name, path=env.get("PATH"))
        if found:
            return Browser(Path(found), _is_snap(Path(found)))
    return None


def profile_dir(browser: Browser, env: Mapping[str, str] | None = None) -> Path:
    """The window's own browser profile. A snap browser may only write in ~/snap/<name>/ or visible dirs."""
    if browser.snap:
        name = "chromium" if "chromium" in browser.path.name else browser.path.name
        return Path.home() / "snap" / name / "common" / "surplus-app"
    return data_home(env) / "surplus" / "app-profile"


@dataclass(frozen=True)
class Rect:
    x: int
    y: int
    w: int
    h: int

    def contains(self, other: Rect) -> bool:
        return (
            other.x >= self.x
            and other.y >= self.y
            and other.x + other.w <= self.x + self.w
            and other.y + other.h <= self.y + self.h
        )


@dataclass(frozen=True)
class Monitor:
    name: str
    rect: Rect
    primary: bool


_MONITOR = re.compile(r"^\s*\d+:\s+\+?(\*?)(\S+)\s+(\d+)/\d+x(\d+)/\d+\+(-?\d+)\+(-?\d+)")


def parse_monitors(xrandr_output: str) -> list[Monitor]:
    """Pure: `xrandr --listmonitors` → monitors (e.g. ` 0: +*HDMI-1 2560/597x1440/336+0+0  HDMI-1`)."""
    out = []
    for line in xrandr_output.splitlines():
        m = _MONITOR.match(line)
        if m:
            star, name, w, h, x, y = m.groups()
            out.append(Monitor(name, Rect(int(x), int(y), int(w), int(h)), primary=star == "*"))
    return out


def monitors() -> list[Monitor]:
    """The screens, via xrandr (X11 and XWayland). Empty when unknown: then the browser decides."""
    if not shutil.which("xrandr"):
        return []
    try:
        res = subprocess.run(
            ["xrandr", "--listmonitors"], capture_output=True, text=True, timeout=5, check=False
        )
    except (OSError, subprocess.SubprocessError):
        return []
    return parse_monitors(res.stdout) if res.returncode == 0 else []


def default_bounds(screens: list[Monitor], max_w: int = 1440, max_h: int = 1000) -> Rect | None:
    """Pure: a window that fits well inside *every* screen, centred on the primary one.

    GNOME opens a new window on the screen with the mouse pointer, whatever position is asked for, so the size
    must fit the smallest screen (room for panels and the title bar).
    """
    if not screens:
        return None
    screen = next((m for m in screens if m.primary), screens[0]).rect
    w = min([max_w] + [int(m.rect.w * 0.85) for m in screens])
    h = min([max_h] + [int(m.rect.h * 0.8) for m in screens])
    return Rect(screen.x + (screen.w - w) // 2, screen.y + (screen.h - h) // 2, w, h)


def _placements(node: object) -> list[Rect]:
    if not isinstance(node, dict):
        return []
    if all(isinstance(node.get(k), int) for k in ("left", "top", "right", "bottom")):
        return [Rect(node["left"], node["top"], node["right"] - node["left"], node["bottom"] - node["top"])]
    return [r for k, v in node.items() if k != "DevToolsApp" for r in _placements(v)]


def saved_placement(profile: Path) -> Rect | None:
    """The window size and position the browser remembered for the dashboard (what you last chose)."""
    try:
        prefs = json.loads((profile / "Default" / "Preferences").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    saved = _placements(prefs.get("browser", {}).get("app_window_placement", {}))
    return saved[0] if saved else None


def choose_bounds(saved: Rect | None, screens: list[Monitor]) -> Rect | None:
    """Pure: your last placement if it lies fully on one screen (its size capped to fit every screen), else a
    default that fits every screen.

    Always explicit: left to itself, the browser has opened the window on the laptop screen, taller than it,
    with its title bar out of reach, even when the remembered placement was fine (ADR 0020).
    """
    default = default_bounds(screens)
    if saved is not None and default is not None and any(m.rect.contains(saved) for m in screens):
        # Your position, but never larger than fits the smallest screen (GNOME may open it on any screen).
        return Rect(saved.x, saved.y, min(saved.w, default.w), min(saved.h, default.h))
    return default


def browser_command(browser: Browser, url: str, profile: Path, bounds: Rect | None = None) -> list[str]:
    """Pure. `url` must carry a one-time code, never the API token (the command line is public).

    `bounds` overrides the browser's own choice of window placement.
    """
    cmd = [
        str(browser.path),
        f"--app={url}",
        f"--user-data-dir={profile}",
        f"--class={WM_CLASS}",
        "--no-first-run",
        "--no-default-browser-check",
    ]
    if bounds is not None:
        cmd += [f"--window-position={bounds.x},{bounds.y}", f"--window-size={bounds.w},{bounds.h}"]
    return cmd


def window_bounds(profile: Path) -> Rect | None:
    """Where the window opens; None only when the screens are unknown (then the browser decides)."""
    return choose_bounds(saved_placement(profile), monitors())


def launch(cmd: list[str]) -> None:
    """Start the window detached: closing the terminal does not close it."""
    subprocess.Popen(  # a fixed argument list, no shell
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )


def open_in_default_browser(url: str) -> None:
    webbrowser.open(url, new=1)


def server_up(base: str) -> bool:
    try:
        return httpx.get(f"{base}/api/health", timeout=1.5).status_code == 200
    except httpx.HTTPError:
        return False


class SignInError(RuntimeError):
    pass


def login_code(base: str, token: str, phone: bool = False) -> str:
    """Ask the running server for a one-time sign-in code (the token travels in a header, not a URL)."""
    try:
        r = httpx.post(
            f"{base}/api/auth/code",
            params={"phone": phone},
            headers={"Authorization": f"Bearer {token}"},
            timeout=5,
        )
    except httpx.HTTPError as exc:
        raise SignInError(f"cannot reach Surplus at {base}: {exc}") from None
    if r.status_code == 404:
        raise SignInError(
            "the running server is older than `surplus app`: restart it (systemctl --user restart surplus)"
        )
    if r.status_code != 200:
        raise SignInError(f"the server refused a sign-in code (HTTP {r.status_code})")
    code = r.json().get("code")
    if not isinstance(code, str) or not code:
        raise SignInError("the server sent no sign-in code")
    return code


def notify(message: str) -> None:
    """Show an error when started from the app menu, where nobody sees the terminal."""
    if shutil.which("notify-send"):
        subprocess.run(
            ["notify-send", "--app-name=Surplus", "-i", "surplus", "Surplus", message],
            capture_output=True,
            timeout=10,
            check=False,
        )
