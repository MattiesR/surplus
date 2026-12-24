"""Why the help chat cannot read a project's source code, in words for the user (T-109).

The answer comes from the folders the CLI is really given, not from a setting: when those folders change, this
changes with them.
"""

from __future__ import annotations

import os
from collections.abc import Sequence
from pathlib import Path


def folder_problem(folder: Path) -> str | None:
    """Why this folder cannot be opened, or None. Only looks at the folder itself, never inside its files."""
    try:
        with os.scandir(folder):
            pass
    except FileNotFoundError:
        return f"the folder {folder} does not exist. It may have been moved, renamed or deleted."
    except NotADirectoryError:
        return f"{folder} is not a folder."
    except PermissionError:
        return f"Surplus has no permission to open {folder}."
    except OSError as exc:  # an unmounted or broken disk
        return f"{folder} cannot be opened ({exc.strerror or type(exc).__name__})."
    if not os.access(folder, os.X_OK):  # the names can be listed, but no file can be opened
        return f"Surplus has no permission to open the files in {folder}."
    return None


def source_problem(folder: Path, readable: Sequence[Path]) -> str | None:
    """Why the chat cannot read the code in `folder`, or None. `readable`: resolved folders the CLI reads."""
    if (problem := folder_problem(folder)) is not None:
        return problem
    if not any(folder.resolve().is_relative_to(root) for root in readable):
        return "the chat may only read its .surplus folder (goals, tasks, decisions and run reports)."
    return None
