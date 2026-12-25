"""Reference files for a project or for one of its tasks (ADR 0057).

They live in `.surplus/references/` (whole project) and `.surplus/references/T-012/` (one task). The folder is
the only authority: a file copied in by hand counts as much as an upload. A note on what a file is for sits
next to it, as text, in the hidden file `.<name>.note`.

Every path component is opened without following links, and the type is read from the content.
"""

from __future__ import annotations

import contextlib
import fcntl
import os
import re
import secrets
import stat
import threading
import unicodedata
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path, PurePath

from surplus.files import (
    HEAD_BYTES,
    SERVED_HEADERS,
    MissingError,
    RefusedError,
    is_binary_type,
    open_at,
    open_dir,
    open_regular,
)
from surplus.projects.repo import SURPLUS_DIR

FOLDER = "references"
MB = 1024 * 1024
MAX_PROJECT_BYTES = 1024 * MB
MAX_NOTE = 1000

_IMAGE, _PDF, _VIDEO, _TEXT = 50 * MB, 50 * MB, 200 * MB, 2 * MB  # text is read into memory to check it


@dataclass(frozen=True)
class FileType:
    media_type: str
    max_bytes: int


TYPES = {
    ".png": FileType("image/png", _IMAGE),
    ".jpg": FileType("image/jpeg", _IMAGE),
    ".jpeg": FileType("image/jpeg", _IMAGE),
    ".webp": FileType("image/webp", _IMAGE),
    ".gif": FileType("image/gif", _IMAGE),
    ".pdf": FileType("application/pdf", _PDF),
    ".mp4": FileType("video/mp4", _VIDEO),
    ".webm": FileType("video/webm", _VIDEO),
    ".mov": FileType("video/quicktime", _VIDEO),
    ".txt": FileType("text/plain; charset=utf-8", _TEXT),
    # As plain text: a browser must show it, not download it, and never as a page.
    ".md": FileType("text/plain; charset=utf-8", _TEXT),
}
_TEXT_SUFFIXES = (".txt", ".md")
_TASK_RE = re.compile(r"T-([0-9]{3,9})")
_UPLOAD_RE = re.compile(r"\.upload\.[0-9a-f]+\.tmp")
_changing = threading.Lock()  # names and the project's total are checked and then used


class NotAllowedTypeError(RefusedError):
    pass


class TooLargeError(RefusedError):
    pass


@dataclass(frozen=True)
class Reference:
    name: str
    task_id: str | None  # None: for the whole project
    media_type: str
    size: int
    modified_at: datetime
    note: str | None


@dataclass(frozen=True)
class Unusable:
    """Something in the folder that is not a reference file, for example a copied file of another type."""

    path: str  # below the references folder
    reason: str


@dataclass
class Listing:
    files: list[Reference] = field(default_factory=list)
    unusable: list[Unusable] = field(default_factory=list)
    used_bytes: int = 0  # of all files, also the unusable ones


# ---------------------------------------------------------------- pure checks


def check_name(name: str) -> str:
    """The name itself if it is safe as one path component, in a header and on screen."""
    if not name or len(name.encode("utf-8", "replace")) > 200:
        raise RefusedError("a file name must have 1 to 200 bytes")
    if "/" in name or "\\" in name:
        raise RefusedError("a file name cannot contain slashes")
    if name.startswith("."):
        raise RefusedError("a file name cannot start with a dot")
    if name != name.strip() or any(unicodedata.category(c) in ("Cc", "Cf", "Cs", "Zl", "Zp") for c in name):
        raise RefusedError("the file name contains characters that are not visible")
    return name


def _folder(task_id: str | None) -> tuple[str, ...]:
    if task_id is None:
        return (SURPLUS_DIR, FOLDER)
    if not _TASK_RE.fullmatch(task_id):
        raise RefusedError(f"{task_id!r} is not a task id")
    return (SURPLUS_DIR, FOLDER, task_id)


def file_type(name: str) -> FileType:
    suffix = PurePath(name).suffix.lower()
    if suffix not in TYPES:
        allowed = ", ".join(s[1:] for s in TYPES)
        raise NotAllowedTypeError(f"files of type {suffix or '(none)'} are not allowed, only {allowed}")
    return TYPES[suffix]


def free_name(name: str, taken: set[str]) -> str:
    """`photo.jpg` or `photo-2.jpg`, ...: phones give every photo the same name. `taken` is casefolded."""
    path, candidate, n = PurePath(name), name, 2
    while candidate.casefold() in taken:
        candidate, n = f"{path.stem}-{n}{path.suffix}", n + 1
    return check_name(candidate)


def project_of(changed: Path) -> Path | None:
    """The project whose reference files a changed path belongs to; not for files still being written."""
    if changed.name.endswith(".tmp"):
        return None
    for path in (changed, *changed.parents):
        if path.name == FOLDER and path.parent.name == SURPLUS_DIR:
            return path.parent.parent
    return None


def response_headers(media_type: str) -> dict[str, str]:
    headers = dict(SERVED_HEADERS)
    if media_type.startswith("text/"):
        headers["Content-Security-Policy"] = "sandbox; default-src 'none'; frame-ancestors 'self'"
    return headers


# ---------------------------------------------------------------- reading


def _size(size: int) -> str:
    return f"{size // MB} MB"


@contextlib.contextmanager
def _closing(fd: int) -> Iterator[int]:
    try:
        yield fd
    finally:
        os.close(fd)


def _inspect(fd: int, name: str) -> FileType:
    """The type of an open file, after every check on its size and content."""
    kind = file_type(name)
    size = os.fstat(fd).st_size
    if size == 0:
        raise RefusedError("it is empty")
    if size > kind.max_bytes:
        raise TooLargeError(f"it is larger than {_size(kind.max_bytes)}, the limit for this type")
    suffix = PurePath(name).suffix.lower()
    if suffix not in _TEXT_SUFFIXES:
        if not is_binary_type(suffix, os.pread(fd, HEAD_BYTES, 0)):
            raise NotAllowedTypeError(f"its content is not {suffix[1:]}")
        return kind
    try:
        text = os.pread(fd, kind.max_bytes, 0).decode("utf-8")
    except UnicodeDecodeError:
        raise NotAllowedTypeError("its content is not UTF-8 text") from None
    if "\0" in text:
        raise NotAllowedTypeError("its content is not text")
    return kind


def _note_name(name: str) -> str:
    return f".{name}.note"


def _clean_note(note: str) -> str | None:
    return " ".join(note.replace("\0", " ").split())[:MAX_NOTE].rstrip() or None


def _read_note(folder: int, name: str) -> str | None:
    try:
        with _closing(open_at(folder, _note_name(name))) as fd:
            return _clean_note(os.pread(fd, MAX_NOTE * 4, 0).decode("utf-8", "replace"))
    except (RefusedError, OSError):
        return None  # a note is a help; the file is what counts


def _reference(folder: int, name: str, task_id: str | None) -> Reference:
    with _closing(open_at(folder, check_name(name))) as fd:
        kind, st = _inspect(fd, name), os.fstat(fd)
    modified = datetime.fromtimestamp(st.st_mtime, UTC)
    return Reference(name, task_id, kind.media_type, st.st_size, modified, _read_note(folder, name))


def _scan(folder: int, task_id: str | None, out: Listing) -> None:
    for name in sorted(os.listdir(folder)):
        if name.startswith("."):
            continue
        try:
            st = os.stat(name, dir_fd=folder, follow_symlinks=False)
            if stat.S_ISDIR(st.st_mode) and task_id is None and _TASK_RE.fullmatch(name):
                below = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=folder)
                with _closing(below):
                    _scan(below, name, out)
                continue
            if stat.S_ISDIR(st.st_mode):
                raise RefusedError("it is a folder; only folders named after a task, like T-012, are read")
            if stat.S_ISREG(st.st_mode):
                out.used_bytes += st.st_size
            out.files.append(_reference(folder, name, task_id))
        except MissingError:
            continue  # deleted just now
        except (RefusedError, OSError) as exc:
            reason = str(exc) if isinstance(exc, RefusedError) else f"it cannot be read: {exc.strerror}"
            shown = name.encode("utf-8", "replace").decode()
            out.unusable.append(Unusable(f"{task_id}/{shown}" if task_id else shown, reason))


def listing(root: Path) -> Listing:
    out = Listing()
    try:
        folder = open_dir(root, _folder(None))
    except MissingError:
        return out
    except RefusedError as exc:
        raise RefusedError(f"the folder {SURPLUS_DIR}/{FOLDER} is not used: {exc}") from None
    with _closing(folder):
        _scan(folder, None, out)
    return out


def _used_bytes(folder: int) -> int:
    """What `listing` counts, without opening the files."""
    used = 0
    for name in os.listdir(folder):
        if name.startswith("."):
            continue
        with contextlib.suppress(FileNotFoundError):
            st = os.stat(name, dir_fd=folder, follow_symlinks=False)
            if stat.S_ISREG(st.st_mode):
                used += st.st_size
            elif stat.S_ISDIR(st.st_mode) and _TASK_RE.fullmatch(name):
                with _closing(
                    os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=folder)
                ) as fd:
                    used += _used_bytes(fd)
    return used


def stored_file(root: Path, name: str, task_id: str | None) -> tuple[Path, FileType]:
    """Where a usable file is, to serve it."""
    parts = (*_folder(task_id), check_name(name))
    with _closing(open_regular(root, parts)) as fd:
        return root.joinpath(*parts), _inspect(fd, name)


def highest_task(root: Path) -> int:
    """The highest task number that has a folder here, also when its task was deleted; 0 for none."""
    try:
        with _closing(open_dir(root, _folder(None))) as folder:
            return max((int(m[1]) for n in os.listdir(folder) if (m := _TASK_RE.fullmatch(n))), default=0)
    except (RefusedError, OSError):
        return 0


# ---------------------------------------------------------------- changing


def keep_out_of_git(root: Path, create: bool = False) -> None:
    """A `.gitignore` inside the folder, for projects that track `.surplus/`. An existing one stays."""
    with contextlib.suppress(RefusedError, OSError):  # a read-only or odd project must still be indexed
        if create:
            os.close(open_dir(root, _folder(None), create=True))
        with _closing(open_dir(root, _folder(None))) as folder:
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
            with _closing(os.open(".gitignore", flags, 0o644, dir_fd=folder)) as fd:
                os.write(fd, b"*\n")


def _new_temp(folder: int) -> tuple[str, int]:
    """A locked temporary file: the lock tells a running upload from one a crash left behind."""
    name = f".upload.{secrets.token_hex(8)}.tmp"
    fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644, dir_fd=folder)
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    return name, fd


def _remove_leftovers(folder: int) -> None:
    for name in os.listdir(folder):
        if _UPLOAD_RE.fullmatch(name):
            with contextlib.suppress(RefusedError, OSError), _closing(open_at(folder, name)) as fd:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                os.unlink(name, dir_fd=folder)


def _write_note(top: int, folder: int, name: str, note: str | None) -> None:
    """Replace or remove the note of `name` in `folder`; `top` is the references folder."""
    if note is None:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(_note_name(name), dir_fd=folder)
        return
    temp, fd = _new_temp(top)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(note + "\n")
        os.rename(temp, _note_name(name), src_dir_fd=top, dst_dir_fd=folder)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(temp, dir_fd=top)
        raise


class Upload:
    """One file on its way to disk: `write` its chunks, then `finish`. Always `close` it; that removes what an
    unfinished upload left. The name, type and announced size are checked before anything is written."""

    def __init__(self, root: Path, name: str, task_id: str | None, size: int | None = None) -> None:
        self.root, self.task_id, self.written = root, task_id, 0
        self.name = check_name(unicodedata.normalize("NFC", name))
        self.kind = file_type(self.name)
        self.folder = _folder(task_id)
        self._top = open_dir(root, _folder(None), create=True)
        self._temp: str | None = None
        self._fd = -1
        try:
            keep_out_of_git(root)
            _remove_leftovers(self._top)
            self.room = MAX_PROJECT_BYTES - _used_bytes(self._top)
            self._check_size(size or 0)
            self._temp, self._fd = _new_temp(self._top)
        except BaseException:
            os.close(self._top)
            raise

    def _check_size(self, size: int) -> None:
        if size > self.kind.max_bytes:
            raise TooLargeError(
                f"{self.name} is larger than {_size(self.kind.max_bytes)}, the limit for this type"
            )
        if size > self.room:
            raise TooLargeError(
                f"this project's reference files would be larger than {_size(MAX_PROJECT_BYTES)} together: "
                "delete some first"
            )

    def write(self, chunk: bytes) -> None:
        self.written += len(chunk)
        self._check_size(self.written)
        view = memoryview(chunk)
        while view:
            view = view[os.write(self._fd, view) :]

    def finish(self, note: str | None = None) -> Reference:
        """Check the content and give the file its place; an existing file is never replaced."""
        assert self._temp is not None
        with _closing(open_at(self._top, self._temp)) as fd:
            try:
                _inspect(fd, self.name)
            except NotAllowedTypeError as exc:
                raise NotAllowedTypeError(f"{self.name} was refused: {exc}") from None
            except RefusedError as exc:
                raise RefusedError(f"{self.name} was refused: {exc}") from None
        os.fsync(self._fd)
        with _changing:
            self.room = MAX_PROJECT_BYTES - _used_bytes(self._top)  # other uploads may have finished
            self._check_size(self.written)
            with _closing(open_dir(self.root, self.folder, create=True)) as folder:
                name = free_name(self.name, {n.casefold() for n in os.listdir(folder)})
                _write_note(self._top, folder, name, _clean_note(note or ""))
                os.rename(self._temp, name, src_dir_fd=self._top, dst_dir_fd=folder)
                self._temp = None
                return _reference(folder, name, self.task_id)

    def close(self) -> None:
        if self._temp is not None:
            with contextlib.suppress(OSError):
                os.unlink(self._temp, dir_fd=self._top)
            self._temp = None
        if self._fd >= 0:
            os.close(self._fd)
            os.close(self._top)
            self._fd = -1


def set_note(root: Path, name: str, task_id: str | None, note: str) -> Reference:
    with (
        _changing,
        _closing(open_dir(root, _folder(None))) as top,
        _closing(open_dir(root, _folder(task_id))) as folder,
    ):
        _reference(folder, name, task_id)
        _write_note(top, folder, name, _clean_note(note))
        return _reference(folder, name, task_id)


def delete(root: Path, name: str, task_id: str | None) -> None:
    """Remove a file and its note. Also for a file that is too large or of another type, never for a link."""
    with _changing:
        with _closing(open_dir(root, _folder(task_id))) as folder:
            os.close(open_at(folder, check_name(name)))
            os.unlink(name, dir_fd=folder)
            _write_note(folder, folder, name, None)
        if task_id is not None:
            with _closing(open_dir(root, _folder(None))) as top, contextlib.suppress(OSError):
                os.rmdir(task_id, dir_fd=top)  # only when empty
