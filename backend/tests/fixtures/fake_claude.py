"""FakeClaude for the get_usage probe: answers control requests from a recorded fixture.

Mode via FAKE_CLAUDE_MODE: ok | exit (dies without answering) | hang | error | prompt_guard.
In every mode, receiving a user message is a hard failure: the probe must never send one.

Called like the reset message (`--system-prompt`, ADR 0040), it replays a recorded one-turn Haiku stream;
modes: ok | exit | hang | refused (an error result). FAKE_CLAUDE_ARGS names a file to dump the call to.

Called like the help chat (`--restricted`), it instead answers the question on stdin with a goals proposal
(or drafted tasks, when the question asks for tasks) for the project that the <surplus_state> block
says the conversation is about (e2e). Resuming any session but its own fails like the real CLI.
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
    if "--resume" in sys.argv and (gone := sys.argv[sys.argv.index("--resume") + 1]) != sid:
        record = json.loads((FIXTURE.parent.parent / "chat" / "session_missing.json").read_text())
        errors = [f"No conversation found with session ID: {gone}"]
        print(json.dumps(record | {"session_id": gone, "errors": errors}))
        sys.exit(1)
    answer = (
        "Here is a draft.\n\n"
        f"```surplus-goals:{pid}\n# Goals\n\n## G1. Render a chart from a CSV file\n\n"
        "Acceptance:\n- a CSV with a header row becomes a line chart\n```\n"
    )
    if "tasks" in question.rpartition("</surplus_state>")[2]:
        answer = (
            "Here are two tasks.\n\n"
            f"```surplus-tasks:{pid}\nDecided: Which separator? → A comma\n- (P1, ~S) Read a CSV file — acceptance: a header row gives the names\n"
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


def reset_message() -> None:
    prompt = sys.stdin.read()
    if dump := os.environ.get("FAKE_CLAUDE_ARGS"):
        keys = [k for k in os.environ if k.startswith(("ANTHROPIC_", "CLAUDE_CODE_OAUTH"))]
        Path(dump).write_text(json.dumps({"argv": sys.argv[1:], "prompt": prompt, "keys": keys}))
    if mode == "hang":
        time.sleep(30)
    if mode == "exit":
        sys.stderr.write("Please run /login\n")
        sys.exit(1)
    if mode == "refused":
        print(json.dumps({"type": "result", "is_error": True, "result": "You have hit your limit"}))
        sys.exit(1)
    sys.stdout.write((FIXTURE.parent / "run_stream.jsonl").read_text())
    sys.exit(0)


if "--system-prompt" in sys.argv:
    reset_message()
if "--restricted" in sys.argv:
    chat()
if "json" in sys.argv:  # one question without tools: the backlog's order (ADR 0069)
    sys.stdin.read()
    order = {
        "links": [{"task": "T-002", "after": "T-001", "why": "It draws what T-001 reads."}],
        "duplicates": [{"task": "T-003", "same_as": "T-002", "why": "Both draw the chart."}],
    }
    print(json.dumps({"type": "result", "is_error": False, "result": json.dumps(order)}))
    sys.exit(0)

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
