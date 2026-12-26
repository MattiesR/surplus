"""Whether the running server and the built pages are older than their own source files (ADR 0053, 0056).

A running Python process keeps the code it started with. After a merge into Surplus's own repository, or any
other change to these files, the new code only works after a restart. The pages in `static/` are built from
`frontend/`: a change there only works after `make build`.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

from pydantic import TypeAdapter, ValidationError

PACKAGE = Path(__file__).resolve().parent
LOCKFILE = PACKAGE.parents[1] / "uv.lock"  # the service installs what it lists at each start (ADR 0019)
LOADED = ("*.py", "*.j2")  # read once by a running server; `static/` is served from disk, so it is not here
STATIC = PACKAGE / "static"
FRONTEND = PACKAGE.parents[1] / "frontend"
BUILT_FROM = "built-from.json"  # written by `frontend/build/builtFrom.ts`: file name → SHA-256
NPM_LOCKFILE = "package-lock.json"
_HASHES = TypeAdapter(dict[str, str])


def fingerprint(package: Path, lockfile: Path) -> str:
    """A hash of the names and contents of everything a running server has loaded."""
    digest = hashlib.sha256()
    for path in [*sorted(p for pattern in LOADED for p in package.rglob(pattern)), lockfile]:
        try:
            content = path.read_bytes()
        except FileNotFoundError:  # no lockfile, or a merge is replacing files right now
            continue
        digest.update(f"{path.name if path == lockfile else path.relative_to(package)}\0".encode())
        digest.update(hashlib.sha256(content).digest())
    return digest.hexdigest()


class RunningSource:
    """Remembers the source at startup. Comparing contents, not dates or commits, also covers merges and pulls
    done by hand, ignores commits that only touch docs or tests, and turns false again after a revert."""

    def __init__(self, package: Path = PACKAGE, lockfile: Path = LOCKFILE) -> None:
        self._package = package
        self._lockfile = lockfile
        self._started_with = fingerprint(package, lockfile)

    def changed(self) -> bool:
        return fingerprint(self._package, self._lockfile) != self._started_with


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
