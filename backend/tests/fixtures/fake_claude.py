"""FakeClaude for the get_usage probe: answers control requests from a recorded fixture.

Mode via FAKE_CLAUDE_MODE: ok | exit (dies without answering) | hang | error | prompt_guard.
In every mode, receiving a user message is a hard failure: the probe must never send one.

Called like the help chat (`--restricted`), it instead answers the question on stdin with a goals proposal
(or drafted tasks, when the question asks for tasks) for the project that the <surplus_state> block
says the conversation is about (e2e).
"""

import json
import os
import re
import sys
import time
from pathlib import Path

FIXTURE = Path(__file__).parent / "probe" / "get_usage_response.json"
mode = os.environ.get("FAKE_CLAUDE_MODE", "ok")


def chat() -> None:
    question = sys.stdin.read()
    m = re.search(r"^This conversation is about project ([a-z0-9_-]+) ", question, re.MULTILINE)
    pid = m.group(1) if m else "unknown"
    sid = "00000000-0000-4000-8000-000000000001"
    answer = (
        "Here is a draft.\n\n"
        f"```surplus-goals:{pid}\n# Goals\n\n## G1. Render a chart from a CSV file\n\n"
        "Acceptance:\n- a CSV with a header row becomes a line chart\n```\n"
    )
    if "tasks" in question.rpartition("</surplus_state>")[2]:
        answer = (
            "Here are two tasks.\n\n"
            f"```surplus-tasks:{pid}\n- (P1, ~S) Read a CSV file — acceptance: a header row gives the names\n"
            "- (P2) Export the chart as PNG\n```\n"
        )
    if "progress" in question.rpartition("</surplus_state>")[2]:
        answer = f"Nothing is merged yet. See the [backlog](/projects/{pid}/backlog)."
    lines = [
        {
            "type": "system",
            "subtype": "init",
            "session_id": sid,
            "model": "fake",
            "tools": ["Glob", "Grep", "Read"],
        },
        {
            "type": "assistant",
            "message": {
                "id": "m1",
                "content": [
                    {"type": "tool_use", "name": "Read", "input": {"file_path": f"/{pid}/.surplus/goals.md"}}
                ],
            },
        },
        {"type": "assistant", "message": {"id": "m2", "content": [{"type": "text", "text": answer}]}},
        {"type": "result", "subtype": "success", "is_error": False, "num_turns": 2, "session_id": sid},
    ]
    for line in lines:
        sys.stdout.write(json.dumps(line) + "\n")
        sys.stdout.flush()
        time.sleep(0.05)
    sys.exit(0)


if "--restricted" in sys.argv:
    chat()

if mode == "exit":
    sys.stderr.write("Invalid API key · Please run /login\n")
    sys.exit(1)

for raw in sys.stdin:
    msg = json.loads(raw)
    if msg.get("type") == "user":
        sys.stderr.write("PROBE SENT A USER MESSAGE\n")
        sys.exit(99)
    if msg.get("type") != "control_request":
        continue
    rid = msg["request_id"]
    sub = msg["request"]["subtype"]
    if sub == "initialize":
        out = {
            "type": "control_response",
            "response": {"subtype": "success", "request_id": rid, "response": {}},
        }
    elif sub == "get_usage":
        if mode == "hang":
            time.sleep(30)
        if mode == "error":
            out = {
                "type": "control_response",
                "response": {"subtype": "error", "request_id": rid, "error": "nope"},
            }
        else:
            recorded = json.loads(FIXTURE.read_text())
            recorded["response"]["request_id"] = rid
            out = recorded
    else:
        continue
    sys.stdout.write(json.dumps(out) + "\n")
    sys.stdout.flush()
