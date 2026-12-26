"""Can the code on disk start? `python -m surplus.startcheck`, run by an older server in a separate process
before it restarts into this code (ADR 0061).

It imports every module and runs the migrations on a new, temporary database: two merged runs that each add a
migration import fine, but would stop the server at its start. It never touches the user's data. Keep this
module's name: a running server of an older version calls it.
"""

from __future__ import annotations

import importlib
import pkgutil
import tempfile
from pathlib import Path

import surplus


def main() -> None:
    for module in pkgutil.walk_packages(surplus.__path__, "surplus."):
        if module.name != __name__:
            importlib.import_module(module.name)
    from surplus.db.session import migrate

    with tempfile.TemporaryDirectory(prefix="surplus-check-") as folder:
        migrate(f"sqlite:///{Path(folder) / 'check.db'}")


if __name__ == "__main__":
    main()
