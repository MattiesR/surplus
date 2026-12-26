"""Whether the running server and the built pages are older than their own source files
(ADR 0053, 0056, 0061).

A running Python process keeps the code it started with. After a merge into Surplus's own repository, or any
other change to these files, the new code only works after a restart.

Two comparisons, both by content and not by date or commit:
- `changed`: the files on disk differ from what the server loaded, saved or half saved. Only worth a note.
- `new_code`: the *committed* code differs. Agent runs wait for it, and Surplus may restart itself for it.

The pages in `static/` are built from `frontend/`: a change there only works after `make build`
(`BuiltPages`).
"""

from __future__ import annotations

import hashlib
import subprocess
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from pydantic import TypeAdapter, ValidationError

from surplus.runner import gitops

PACKAGE = Path(__file__).resolve().parent
LOCKFILE = PACKAGE.parents[1] / "uv.lock"  # the service installs what it lists at each start (ADR 0019)
# Read once by a running server; migrations are `*.py` too. `static/` is served from disk, so it is not here.
LOADED = ("*.py", "*.j2")
GIT_SECONDS = 20.0
STATIC = PACKAGE / "static"
FRONTEND = PACKAGE.parents[1] / "frontend"
BUILT_FROM = "built-from.json"  # written by `frontend/build/builtFrom.ts`: file name → SHA-256
NPM_LOCKFILE = "package-lock.json"
_HASHES = TypeAdapter(dict[str, str])

Files = Mapping[str, str]  # path below the repository → git's hash of the content


def _blob(content: bytes) -> str:
    """The name git gives this content, so files on disk and in a commit can be compared."""
    return hashlib.sha1(b"blob %d\0" % len(content) + content, usedforsecurity=False).hexdigest()


def on_disk(package: Path, lockfile: Path) -> Files:
    """Everything a running server has loaded, as it is on disk now."""
    root = lockfile.parent
    out: dict[str, str] = {}
    for path in [*(p for pattern in LOADED for p in package.rglob(pattern)), lockfile]:
        try:
            out[path.relative_to(root).as_posix()] = _blob(path.read_bytes())
        except FileNotFoundError:  # no lockfile, or a merge is replacing files right now
            continue
    return out


def committed(package: Path, lockfile: Path) -> Files | None:
    """The same files in the current commit; None when this is no git checkout."""
    root = lockfile.parent
    names = (package.relative_to(root).as_posix(), lockfile.name)
    try:
        listing = gitops.git(root, "ls-tree", "-r", "-z", "HEAD", "--", *names, timeout=GIT_SECONDS)
    except (gitops.GitError, OSError, subprocess.TimeoutExpired):
        return None
    out: dict[str, str] = {}
    for entry in filter(None, listing.split("\0")):
        meta, _, name = entry.partition("\t")
        if name == lockfile.name or any(Path(name).match(pattern) for pattern in LOADED):
            out[name] = meta.split()[2]
    return out


@dataclass(frozen=True)
class NewCode:
    """Committed code that this server does not run yet."""

    version: str  # the same for the same contents, whatever the commit
    uncommitted: tuple[str, ...]  # files on disk that differ from the commit: a restart would load those
    new_packages: bool  # uv.lock changed too


def compare(loaded: Files, started_at: Files | None, commit: Files | None, disk: Files) -> NewCode | None:
    """Pure. None when the commit has nothing new for a server that loaded `loaded` at commit `started_at`."""
    if commit is None or started_at is None or commit in (started_at, loaded):
        return None
    digest = hashlib.sha256("".join(f"{n}\0{h}\n" for n, h in sorted(commit.items())).encode())
    return NewCode(
        digest.hexdigest(),
        tuple(sorted(n for n in {*commit, *disk} if commit.get(n) != disk.get(n))),
        loaded.get(LOCKFILE.name) != commit.get(LOCKFILE.name),
    )


class RunningSource:
    """Remembers the source at startup. Comparing contents also covers merges and pulls done by hand, ignores
    commits that only touch docs or tests, and turns false again after a revert."""

    def __init__(self, package: Path = PACKAGE, lockfile: Path = LOCKFILE) -> None:
        self._package = package
        self._lockfile = lockfile
        self._loaded = on_disk(package, lockfile)
        self._started_at = committed(package, lockfile)

    @property
    def root(self) -> Path:
        return self._lockfile.parent

    def changed(self) -> bool:
        return on_disk(self._package, self._lockfile) != self._loaded

    def new_code(self) -> NewCode | None:
        commit = committed(self._package, self._lockfile)
        if commit is None or commit in (self._started_at, self._loaded):
            return None
        return compare(self._loaded, self._started_at, commit, on_disk(self._package, self._lockfile))


def _sha256(path: Path) -> str | None:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:  # removed, or a merge is replacing files right now
        return None


class BuiltPages:
    """Compares the pages in `static/` with the files they were built from. The build itself lists those
    files, so tests and other files that are not in the pages never count."""

    def __init__(self, frontend: Path = FRONTEND, static: Path = STATIC) -> None:
        self._frontend = frontend
        self._static = static

    def changed(self) -> set[str]:
        """The files that differ from the built pages; empty without pages or without sources to compare."""
        if not self._frontend.is_dir() or not (self._static / "index.html").is_file():
            return set()
        try:
            built = _HASHES.validate_json((self._static / BUILT_FROM).read_bytes())
        except (OSError, ValidationError):  # built before ADR 0056: everything counts as changed
            built = {}
        public = (p for p in (self._frontend / "public").rglob("*") if p.is_file())  # a new one counts too
        names = {
            *built,
            "index.html",
            NPM_LOCKFILE,
            *(p.relative_to(self._frontend).as_posix() for p in public),
        }
        return {name for name in names if built.get(name) != _sha256(self._frontend / name)}
