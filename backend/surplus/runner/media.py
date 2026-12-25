"""Files an agent hands over with its run (ADR 0056): from the run's /media folder into the project's
`.surplus/runs/media/r<id>/`.

The agent controls everything in /media, also while Surplus reads it, so nothing there is trusted: every path
component is opened without following links, only regular files are copied, and the checks look at the copy.
A file that cannot be kept becomes a `Refused` with a reason; it never raises.
"""

from __future__ import annotations

import contextlib
import errno
import os
import re
import stat
import tempfile
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path, PurePosixPath

from surplus.runner.container import MEDIA
from surplus.runner.report import Media, Question, RunReport

MAX_FILES = 20
MAX_FILE_BYTES = 50 * 1024 * 1024
MAX_TOTAL_BYTES = 100 * 1024 * 1024
MAX_HTML_BYTES = 10 * 1024 * 1024  # these are read into memory to check them

MEDIA_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".svg": "image/svg+xml",
    ".pdf": "application/pdf",
    ".mp4": "video/mp4",
    ".webm": "video/webm",
    ".html": "text/html; charset=utf-8",
}
_TEXT = (".svg", ".html")
_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,119}")


class _RefusedError(Exception):
    pass


@dataclass(frozen=True)
class Refused:
    file: str
    reason: str


@dataclass
class Collected:
    report: RunReport  # its media lists hold only kept files, by their stored names
    kept: list[str] = field(default_factory=list)
    refused: list[Refused] = field(default_factory=list)


# ---------------------------------------------------------------- pure checks


def _parts(file: str) -> tuple[str, ...]:
    """The path below /media, or a refusal."""
    path = PurePosixPath(file)
    if path.is_absolute():
        if not path.is_relative_to(MEDIA):
            raise _RefusedError(f"it is outside {MEDIA}")
        path = path.relative_to(MEDIA)
    if ".." in path.parts or "\0" in file:
        raise _RefusedError(f"it is outside {MEDIA}")
    if not path.parts:
        raise _RefusedError("no file name")
    if path.suffix.lower() not in MEDIA_TYPES:
        raise _RefusedError(f"files of type {path.suffix or '(none)'} are not allowed")
    return path.parts


def _stored_name(parts: tuple[str, ...], taken: set[str]) -> str:
    """A flat name that is safe in a URL, a Markdown link and on any file system."""
    path = PurePosixPath("-".join(parts))
    stem = re.sub(r"[^A-Za-z0-9_]+", "-", path.stem).strip("-_")[:80] or "file"
    name, n = f"{stem}{path.suffix.lower()}", 2
    while name.lower() in taken:
        name, n = f"{stem}-{n}{path.suffix.lower()}", n + 1
    return name


class _Loads(HTMLParser):
    """Finds the first thing an HTML page would load from outside itself. A help for the agent's mistakes, not
    a security check: the Content-Security-Policy it is served with is what blocks the network."""

    LOADING = frozenset({"src", "srcset", "poster", "data", "background"})

    def __init__(self) -> None:
        super().__init__()
        self.found: str | None = None
        self._style = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._style = tag == "style"
        values = {k: (v or "").strip() for k, v in attrs}
        for key, value in values.items():
            loads = key in self.LOADING or (
                key in ("href", "xlink:href")
                and (
                    tag in ("image", "use")
                    or (tag == "link" and "stylesheet" in values.get("rel", "").lower())
                )
            )
            if loads and value and not value.lower().startswith(("data:", "blob:", "#", "about:")):
                self.found = self.found or value
            if key == "style":
                self._css(value)

    def handle_endtag(self, tag: str) -> None:
        self._style = False

    def handle_data(self, data: str) -> None:
        if self._style:
            self._css(data)

    def _css(self, css: str) -> None:
        if m := re.search(
            r"""(?:@import\s+|url\(\s*)["']?(?!data:|blob:|#|url\()([^"')\s;]+)""", css, re.IGNORECASE
        ):
            self.found = self.found or m.group(1)


def _content_problem(suffix: str, path: Path) -> str | None:
    """Why the copied file is not what its name says, or None."""
    with path.open("rb") as fh:
        head = fh.read(16)
    ok = {
        ".png": head.startswith(b"\x89PNG\r\n\x1a\n"),
        ".jpg": head.startswith(b"\xff\xd8\xff"),
        ".jpeg": head.startswith(b"\xff\xd8\xff"),
        ".webp": head[:4] == b"RIFF" and head[8:12] == b"WEBP",
        ".gif": head.startswith((b"GIF87a", b"GIF89a")),
        ".pdf": head.startswith(b"%PDF-"),
        ".mp4": head[4:8] == b"ftyp",
        ".webm": head.startswith(b"\x1a\x45\xdf\xa3"),
    }
    if suffix not in _TEXT:
        return None if ok[suffix] else f"its content is not {suffix[1:]}"
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return "it is not UTF-8 text"
    if suffix == ".svg":
        return None if "<svg" in text else "its content is not svg"
    page = _Loads()
    page.feed(text)
    page.close()
    return f"it is not self-contained: it loads {page.found[:100]}" if page.found else None


def _option(question: Question, option: str | None) -> str | None:
    """The full text of the option a file belongs to: agents name it by its text or its letter ("A")."""
    want = (option or "").strip()
    if not want:
        return None
    if want in question.options:
        return want
    hits = [o for o in question.options if re.match(re.escape(want) + r"(?!\w)", o)]
    return hits[0] if len(hits) == 1 else None


# ---------------------------------------------------------------- copying


def _open(root: Path, parts: tuple[str, ...]) -> int:
    """Open a regular file below `root`; never follows a link in any component, nor waits on a FIFO."""
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for part in parts[:-1]:
            below = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = below
        file = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
        if not stat.S_ISREG(os.fstat(file).st_mode):
            os.close(file)
            raise _RefusedError("it is not a regular file")
        return file
    except OSError as exc:
        if exc.errno == errno.ENOENT:
            raise _RefusedError("there is no such file") from None
        if exc.errno in (errno.ELOOP, errno.ENOTDIR):
            raise _RefusedError("it is a symlink, or in a folder that is one") from None
        raise
    finally:
        os.close(fd)


def _copy(source: Path, parts: tuple[str, ...], target: Path, room: int) -> int:
    """Copy one file to `target` if it passes every check; returns its size."""
    suffix = PurePosixPath(parts[-1]).suffix.lower()
    limit = MAX_HTML_BYTES if suffix in _TEXT else MAX_FILE_BYTES
    with os.fdopen(_open(source, parts), "rb") as src:
        fd, tmp = tempfile.mkstemp(prefix=".media.", suffix=".tmp", dir=target.parent)
        try:
            size = 0
            with os.fdopen(fd, "wb") as out:
                while chunk := src.read(1024 * 1024):  # counted here: the file may still be growing
                    size += len(chunk)
                    if size > limit:
                        raise _RefusedError(f"it is larger than {limit // 1024**2} MB")
                    if size > room:
                        raise _RefusedError(
                            f"the run's files are larger than {MAX_TOTAL_BYTES // 1024**2} MB together"
                        )
                    out.write(chunk)
            if problem := _content_problem(suffix, Path(tmp)):
                raise _RefusedError(problem)
            os.replace(tmp, target)
            return size
        finally:
            Path(tmp).unlink(missing_ok=True)


def media_dir(runs_dir: Path, run_name: str) -> Path:
    return runs_dir / "media" / run_name


def _prepare(runs_dir: Path, run_name: str) -> Path:
    target = media_dir(runs_dir, run_name)
    target.mkdir(parents=True, exist_ok=True)
    if target.resolve() != runs_dir.resolve() / "media" / run_name:
        raise OSError(f"{target} leads outside the project's runs folder")
    ignore = target.parent / ".gitignore"  # projects that track `.surplus/` should not collect videos in git
    if not ignore.exists():
        ignore.write_text("*\n", encoding="utf-8")
    return target


def collect(source: Path, runs_dir: Path, run_name: str, rep: RunReport) -> Collected:
    """Copy the files `rep` lists; the returned report lists only those that were kept."""
    done = Collected(rep)
    stored: dict[tuple[str, ...], str | None] = {}  # None: refused before
    total = 0

    def keep(item: Media) -> str | None:
        nonlocal total
        parts: tuple[str, ...] | None = None
        try:
            parts = _parts(item.file)
            if parts in stored:
                return stored[parts]
            stored[parts] = None
            if len(done.kept) >= MAX_FILES:
                raise _RefusedError(f"a run can hand over at most {MAX_FILES} files")
            name = _stored_name(parts, {k.lower() for k in done.kept})
            target = _prepare(runs_dir, run_name) / name
            total += _copy(source, parts, target, MAX_TOTAL_BYTES - total)
        except _RefusedError as exc:
            done.refused.append(Refused(item.file[:200], str(exc)))
            return None
        except (OSError, ValueError) as exc:
            reason = exc.strerror if isinstance(exc, OSError) and exc.strerror else str(exc)
            done.refused.append(Refused(item.file[:200], f"it could not be copied: {reason}"))
            return None
        stored[parts] = name
        done.kept.append(name)
        return name

    def kept(items: list[Media], question: Question | None = None) -> list[Media]:
        out = []
        for item in items:
            if name := keep(item):
                option = _option(question, item.option) if question else None
                out.append(Media(file=name, caption=item.caption, option=option))
        return out

    questions = [q.model_copy(update={"media": kept(q.media, q)}) for q in rep.questions]
    done.report = rep.model_copy(update={"questions": questions, "media": kept(rep.media)})
    if not done.kept:
        with contextlib.suppress(OSError):
            media_dir(runs_dir, run_name).rmdir()
    return done


# ---------------------------------------------------------------- serving


def stored_file(runs_dir: Path, run_name: str, name: str) -> Path | None:
    """A kept file by its stored name, or None. A link in the project's folder is never followed."""
    if not _NAME_RE.fullmatch(name) or Path(name).suffix not in MEDIA_TYPES:
        return None
    path = media_dir(runs_dir, run_name) / name
    inside = path.resolve() == runs_dir.resolve() / "media" / run_name / name
    return path if inside and path.is_file() else None


# Never same-origin with the dashboard (`sandbox` without allow-same-origin), nothing loaded from outside.
_NOTHING = (
    "default-src 'none'; style-src 'unsafe-inline'; img-src data: blob:; font-src data:; "
    "media-src data: blob:"
)
_LOCKED = "base-uri 'none'; form-action 'none'; frame-ancestors 'self'"
_STATIC = f"sandbox; {_NOTHING}; {_LOCKED}"
_SCRIPTED = f"sandbox allow-scripts; {_NOTHING}; script-src 'unsafe-inline'; webrtc 'block'; {_LOCKED}"
# No sandbox stops a scripted page from sending its own window to another address. In a frame the dashboard's
# policy does; so only there may scripts run.
DASHBOARD_CSP = "frame-src 'self'"


def response_headers(name: str, framed: bool) -> dict[str, str]:
    """`framed`: the browser says it loads the file into a frame (`Sec-Fetch-Dest: iframe`)."""
    headers = {
        "X-Content-Type-Options": "nosniff",
        "Cross-Origin-Resource-Policy": "same-origin",  # other local servers share this site's cookies
        "Referrer-Policy": "no-referrer",
        "X-DNS-Prefetch-Control": "off",
        "Cache-Control": "private, no-cache",
    }
    if Path(name).suffix in _TEXT:
        scripted = framed and Path(name).suffix == ".html"
        headers["Content-Security-Policy"] = _SCRIPTED if scripted else _STATIC
        headers["Vary"] = "Sec-Fetch-Dest"
    return headers
