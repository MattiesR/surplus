"""The real server process: it stops at once, also while a page is open."""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path


def test_an_open_page_does_not_hold_up_the_stop(tmp_path: Path) -> None:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    env = {k: v for k, v in os.environ.items() if not k.startswith("SURPLUS_")} | {
        "SURPLUS_DATA_DIR": str(tmp_path / "data"),
        "SURPLUS_CONFIG_DIR": str(tmp_path / "config"),
        "SURPLUS_CLAUDE_DIR": str(tmp_path / "claude"),
        "SURPLUS_PROJECTS_ROOT": str(tmp_path / "projects"),
        "SURPLUS_CLAUDE_BIN": str(tmp_path / "no-claude"),
    }
    log = tmp_path / "log"
    with log.open("w") as out:
        serve = [sys.executable, "-c", "from surplus.cli import app; app()", "serve", "--port", str(port)]
        proc = subprocess.Popen(serve, env=env, stdout=out, stderr=out)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        deadline = time.monotonic() + 30
        while True:
            try:
                token = (tmp_path / "config/api_token").read_text().strip()
                req = urllib.request.Request(
                    f"http://127.0.0.1:{port}/api/events", headers={"Authorization": f"Bearer {token}"}
                )
                page = opener.open(req, timeout=10)
                break
            except OSError:
                assert proc.poll() is None and time.monotonic() < deadline, log.read_text()
                time.sleep(0.1)
        with page:
            assert page.readline() == b": connected\n"
            asked = time.monotonic()
            proc.terminate()
            proc.wait(20)
            took = time.monotonic() - asked
        assert "graceful shutdown exceeded" not in log.read_text() and took < 4.5
    finally:
        proc.kill()
        proc.wait()
