"""Joins the entries in docs/changelog.d/ into docs/changelog.md (`make changelog`; T-221).

Every run adds its entry as its own file, because runs that all edit the top of one file conflict with each
other. The order depends only on the files: newest date first, then the highest task number.
Nothing is written unless every entry is valid, and no entry is removed before the changelog holds its text.
"""

from __future__ import annotations

import os
import re
import sys
from dataclasses import dataclass
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GUIDE = "README.md"  # explains the folder, and keeps it in git when there are no entries
HEADING = re.compile(r"## \S.* · (\d{4}-\d{2}-\d{2})")


class ChangelogError(Exception):
    """An entry cannot be joined; the message names the file and what to change."""


@dataclass(frozen=True)
class Entry:
    path: Path
    day: date
    text: str  # without blank lines around it

    @property
    def order(self) -> tuple[date, list[int], str]:
        return self.day, [int(n) for n in re.findall(r"\d+", self.path.name)], self.path.name


def parse(path: Path) -> Entry:
    if path.is_symlink() or not path.is_file() or path.suffix != ".md":
        raise ChangelogError(f"{path.name}: only .md files belong in this folder")
    try:
        text = path.read_text(encoding="utf-8").strip()
    except UnicodeDecodeError as error:
        raise ChangelogError(f"{path.name}: not UTF-8 text") from error
    first = text.partition("\n")[0].rstrip()
    match = HEADING.fullmatch(first)
    try:
        day = date.fromisoformat(match[1]) if match else None
    except ValueError:
        day = None
    if day is None:
        raise ChangelogError(f"{path.name}: the first line must look like '## Title (T-123) · 2026-12-31'")
    return Entry(path, day, text)


def entries(folder: Path) -> list[Entry]:
    """The waiting entries in the order they get in the changelog. Hidden files are left alone."""
    found = [parse(p) for p in folder.iterdir() if p.name != GUIDE and not p.name.startswith(".")]
    return sorted(found, key=lambda entry: entry.order, reverse=True)


def insert(changelog: str, texts: list[str]) -> str:
    """The changelog with `texts` above its first entry; everything that was there stays as it is."""
    # An interrupted join leaves files whose text is already in the changelog.
    new = [text for text in texts if f"\n{text}\n" not in f"\n{changelog}\n"]
    if not new:
        return changelog
    first = re.search(r"^## ", changelog, re.M)
    at = first.start() if first else len(changelog)
    before = changelog[:at]
    if before and not before.endswith("\n\n"):
        before = before.rstrip("\n") + "\n\n"
    return before + "\n\n".join(new) + "\n" + ("\n" + changelog[at:] if first else "")


def join(changelog: Path, folder: Path) -> list[Entry]:
    waiting = entries(folder)
    if waiting:
        # Bytes, so that Python does not change the line endings of existing entries.
        joined = insert(changelog.read_bytes().decode("utf-8"), [entry.text for entry in waiting])
        temporary = changelog.with_name(f".{changelog.name}.tmp")
        temporary.write_bytes(joined.encode("utf-8"))
        os.replace(temporary, changelog)
        for entry in waiting:
            entry.path.unlink()
    return waiting


def main() -> int:
    try:
        joined = join(ROOT / "docs/changelog.md", ROOT / "docs/changelog.d")
    except ChangelogError as error:
        print(f"Nothing changed. docs/changelog.d/{error}", file=sys.stderr)
        return 1
    for entry in joined:
        print(f"joined {entry.path.name}")
    print(f"Entries joined into docs/changelog.md: {len(joined)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
