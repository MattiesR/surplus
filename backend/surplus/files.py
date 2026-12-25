"""Opening and checking files that Surplus did not write itself: files from agents (ADR 0056) and the user's
reference files (ADR 0057). Links are never followed, and types are read from content.
"""

from __future__ import annotations

import contextlib
import errno
import os
import stat
from pathlib import Path


class RefusedError(Exception):
    """The text completes "the file was refused: ..."."""


class MissingError(RefusedError):
    pass


def _refusal(exc: OSError) -> Exception:
    if exc.errno == errno.ENOENT:
        return MissingError("there is no such file")
    if exc.errno in (errno.ELOOP, errno.ENOTDIR):
        return RefusedError("it is a symlink, or in a folder that is one")
    return exc


def open_dir(root: Path, parts: tuple[str, ...], create: bool = False) -> int:
    """A descriptor of the folder `parts` below `root`. Neither may be a link; `create` makes missing ones."""
    try:
        fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError as exc:
        raise _refusal(exc) from None
    try:
        for part in parts:
            if create:
                with contextlib.suppress(FileExistsError):
                    os.mkdir(part, dir_fd=fd)
            below = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = below
        return fd
    except OSError as exc:
        os.close(fd)
        raise _refusal(exc) from None


def open_at(folder: int, name: str) -> int:
    """Open a regular file in an open folder; never follows a link, nor waits on a FIFO."""
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
    except OSError as exc:
        raise _refusal(exc) from None
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise RefusedError("it is not a regular file")
    return fd


def open_regular(root: Path, parts: tuple[str, ...]) -> int:
    folder = open_dir(root, parts[:-1])
    try:
        return open_at(folder, parts[-1])
    finally:
        os.close(folder)


HEAD_BYTES = 128
# `ftyp` files that are pictures or sound, not video.
_NOT_VIDEO = (b"heic", b"heix", b"hevc", b"mif1", b"msf1", b"avif", b"avis", b"M4A ", b"M4B ")


def is_binary_type(suffix: str, head: bytes) -> bool:
    """Whether a file that starts with `head` (HEAD_BYTES) is what `suffix` says. Not for text types."""
    match suffix:
        case ".png":
            return head.startswith(b"\x89PNG\r\n\x1a\n")
        case ".jpg" | ".jpeg":
            return head.startswith(b"\xff\xd8\xff")
        case ".webp":
            return head[:4] == b"RIFF" and head[8:12] == b"WEBP"
        case ".gif":
            return head.startswith((b"GIF87a", b"GIF89a"))
        case ".pdf":
            return head.startswith(b"%PDF-")
        case ".mp4":
            return head[4:8] == b"ftyp" and head[8:12] not in _NOT_VIDEO
        case ".mov":  # files from before `ftyp` existed start with another atom
            return (head[4:8] == b"ftyp" and head[8:12] not in _NOT_VIDEO) or (
                head[4:8] in (b"moov", b"mdat", b"wide", b"free", b"skip")
            )
        case ".webm":
            return head.startswith(b"\x1a\x45\xdf\xa3")
    return False


# For every file served to the browser from outside Surplus's own pages.
SERVED_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Cross-Origin-Resource-Policy": "same-origin",  # other local servers share this site's cookies
    "Referrer-Policy": "no-referrer",
    "X-DNS-Prefetch-Control": "off",
    "Cache-Control": "private, no-cache",
}
