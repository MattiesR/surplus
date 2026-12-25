"""Whether the running server is older than its own source files (ADR 0053).

A running Python process keeps the code it started with. After a merge into Surplus's own repository, or any
other change to these files, the new code only works after a restart.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

PACKAGE = Path(__file__).resolve().parent
LOCKFILE = PACKAGE.parents[1] / "uv.lock"  # the service installs what it lists at each start (ADR 0019)
LOADED = ("*.py", "*.j2")  # read once by a running server; `static/` is served from disk, so it is not here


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
