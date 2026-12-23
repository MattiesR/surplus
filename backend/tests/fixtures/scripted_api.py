"""A stand-in for the model API on 127.0.0.1, so a test can drive the real CLI's tools without quota or a login.

The first answer asks for every tool call at once; the next one ends the turn. The tool results the CLI sends back are
what the model would have seen.
"""

from __future__ import annotations

import json
import subprocess
import threading
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

Call = tuple[str, dict[str, str]]
CLI_TIMEOUT = 300  # it takes about a second; on a machine full of agents it once took over 90


@dataclass(frozen=True)
class ToolResult:
    text: str
    is_error: bool


def _events(blocks: list[dict[str, Any]], stop: str) -> bytes:
    message = {
        "id": f"msg_{stop}",
        "type": "message",
        "role": "assistant",
        "model": "scripted",
        "content": [],
        "stop_reason": None,
        "usage": {"input_tokens": 1, "output_tokens": 1},
    }
    events: list[dict[str, Any]] = [{"type": "message_start", "message": message}]
    for i, block in enumerate(blocks):
        if block["type"] == "text":
            start, delta = {**block, "text": ""}, {"type": "text_delta", "text": block["text"]}
        else:
            start = {**block, "input": {}}
            delta = {"type": "input_json_delta", "partial_json": json.dumps(block["input"])}
        events += [
            {"type": "content_block_start", "index": i, "content_block": start},
            {"type": "content_block_delta", "index": i, "delta": delta},
            {"type": "content_block_stop", "index": i},
        ]
    events += [
        {"type": "message_delta", "delta": {"stop_reason": stop}, "usage": {"output_tokens": 1}},
        {"type": "message_stop"},
    ]
    return "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events).encode()


def run_tools(argv: list[str], cwd: Path, home: Path, path: str, calls: list[Call]) -> list[ToolResult]:
    """Run the CLI with an empty home and a dummy key, and return the result of each tool call, in order."""
    results: dict[str, ToolResult] = {}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            pass

        def do_POST(self) -> None:
            body = json.loads(self.rfile.read(int(self.headers.get("content-length", 0))) or b"{}")
            if not self.path.split("?")[0].endswith("/v1/messages"):
                self.send_error(404)
                return
            for message in body.get("messages", []) if body.get("tools") else []:
                content = message["content"]
                for b in content if isinstance(content, list) else []:
                    if b.get("type") == "tool_result":
                        raw = b.get("content")
                        text = raw if isinstance(raw, str) else json.dumps(raw)
                        results[b["tool_use_id"]] = ToolResult(text, bool(b.get("is_error")))
            if results or not body.get("tools"):
                out = _events([{"type": "text", "text": "ok"}], "end_turn")
            else:
                out = _events(
                    [
                        {"type": "tool_use", "id": f"toolu_{i}", "name": name, "input": args}
                        for i, (name, args) in enumerate(calls)
                    ],
                    "tool_use",
                )
            self.send_response(200)
            self.send_header("content-type", "text/event-stream")
            self.end_headers()
            self.wfile.write(out)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        # A complete environment, not an addition to ours: no login, token or proxy of this machine is in it.
        env = {
            "PATH": path,
            "HOME": str(home),
            "CLAUDE_CONFIG_DIR": str(home / ".claude"),
            "ANTHROPIC_API_KEY": "dummy",
            "ANTHROPIC_BASE_URL": f"http://127.0.0.1:{server.server_port}",
            "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
            "DISABLE_AUTOUPDATER": "1",
        }
        proc = subprocess.run(
            argv,
            cwd=cwd,
            env=env,
            input="go",
            text=True,
            capture_output=True,
            timeout=CLI_TIMEOUT,
            check=False,
        )
    finally:
        server.shutdown()
        server.server_close()
    assert len(results) == len(calls), f"exit {proc.returncode}: {proc.stderr[-500:]} {proc.stdout[-500:]}"
    return [results[f"toolu_{i}"] for i in range(len(calls))]
