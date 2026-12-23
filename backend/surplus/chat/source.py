"""Which source code a chat may read, and which files it never may (ADR 0046).

- The folder of the project the chat is about joins the readable folders; other projects stay limited to
  `.surplus/`.
- Secret files stay unreadable in every readable folder. The CLI enforces it: its `Read` deny rules also cover
  Glob and Grep, ignore upper and lower case, and are checked against the target of a symlink.
  `test_chat_source.py` runs the real CLI against these patterns.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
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
