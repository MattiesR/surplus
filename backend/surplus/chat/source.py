"""Which source code a chat may read, and which files it never may (ADR 0050).

- The folder of the project the chat is about joins the readable folders; other projects stay limited to
  `.surplus/`.
- Secret files stay unreadable in every readable folder. The CLI enforces it: its `Read` deny rules also cover
  Glob and Grep, ignore upper and lower case, and are checked against the target of a symlink.
  `test_chat_source.py` runs the real CLI against these patterns.
- When a project's source code cannot be read, `source_problem` says why, in words for the user (T-109). The
  answer comes from the folders the CLI is really given, not from a setting.
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterable, Sequence
from pathlib import Path

from surplus.projects.repo import UnsafePathError, check_path_safe

# Names of files and folders, at any depth. A denied folder denies everything in it.
SECRET_NAMES = (
    # Git: old commits can hold deleted secrets, and `config` can hold a token in a remote URL.
    ".git",
    ".git-credentials",
    # Environment files, templates such as .env.example included: they sometimes hold real values.
    ".env*",
    "*.env",
    # Private keys and key stores.
    "*.pem",
    "*.key",
    "*.ppk",
    "*.p8",
    "*.p12",
    "*.pfx",
    "*.jks",
    "*.keystore",
    "*.kdbx",
    "id_rsa*",
    "id_dsa*",
    "id_ecdsa*",
    "id_ed25519*",
    # Credentials of common tools.
    ".ssh",
    ".aws",
    ".azure",
    ".gcloud",
    ".gnupg",
    ".kube",
    ".docker",
    ".netrc",
    ".npmrc",
    ".pypirc",
    ".pgpass",
    ".htpasswd",
    ".credentials*",
    "credentials.json",
    "client_secret*.json",
    "service-account*.json",
    "service_account*.json",
    "secrets.json",
    "secrets.toml",
    "secrets.yaml",
    "secrets.yml",
    "*.tfstate",
    "*.tfstate.*",
    "*.tfvars",
)


def deny_settings() -> str:
    """The value of the CLI's `--settings`. `//` anchors a rule at the root of the file system."""
    return json.dumps({"permissions": {"deny": [f"Read(//**/{name})" for name in SECRET_NAMES]}})


def source_folder(folder: Path, others: Iterable[Path], home: Path, protected: tuple[Path, ...]) -> Path:
    """The project folder a chat may read, resolved. UnsafePathError when it holds more than the project.

    Checked for every question: a folder found by the scan was never checked, and others may have changed.
    """
    p = check_path_safe(folder, home, protected)
    for other in others:
        if other.resolve().is_relative_to(p):
            raise UnsafePathError(f"{p} also holds another project ({other})")
    return p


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


def source_problem(folder: Path, readable: Sequence[Path], refusal: str | None = None) -> str | None:
    """Why the chat cannot read the code in `folder`, or None. `readable`: resolved folders the CLI reads.

    `refusal`: why the folder was not added to them, if `source_folder` refused it.
    """
    if (problem := folder_problem(folder)) is not None:
        return problem
    if not any(folder.resolve().is_relative_to(root) for root in readable):
        only = "the chat may only read its .surplus folder (goals, tasks, decisions and run reports)"
        return f"{only}: {refusal}." if refusal else f"{only}."
    return None
