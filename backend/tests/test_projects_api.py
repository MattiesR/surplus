from __future__ import annotations

import json
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from surplus.api.app import create_app
from surplus.api.auth import CSRF_COOKIE, CSRF_HEADER, load_or_create_token
from surplus.clock import FakeClock
from surplus.config import Paths, Settings
from surplus.projects.assist import build_prompt, parse_reply
from surplus.projects.documents import Decision, parse_decisions
from surplus.runner.prompt import MAX_DECISIONS, decision_lines

BASE = "http://127.0.0.1:8765"


@pytest.fixture
def client(paths: Paths, clock: FakeClock, tmp_path: Path) -> Iterator[TestClient]:
    fake = tmp_path / "claude-assist"
    reply = json.dumps({"goals": [{"title": "Ship a CLI", "acceptance": ["prints help", "exits 0"]}]})
    envelope = json.dumps({"type": "result", "is_error": False, "result": f"Here you go:\n{reply}"})
    fake.write_text(f"#!{sys.executable}\nimport sys\nprint({envelope!r})\n")
    fake.chmod(0o755)
    p = Paths(paths.data_dir, paths.config_dir, paths.claude_dir, projects_root=tmp_path / "projects")
    app = create_app(p, Settings(claude_bin=str(fake)), clock, background=False)
    with TestClient(app, base_url=BASE) as c:
        token = load_or_create_token(p.api_token_file)
        c.get(f"/auth?token={token}", follow_redirects=False)
        c.headers[CSRF_HEADER] = c.cookies[CSRF_COOKIE]
        yield c


def _create(client: TestClient, **extra: object) -> dict[str, object]:
    body = {
        "name": "My Cool Idea",
        "description": "Turns CSV into charts.",
        "goals": [{"title": "Ship a CLI", "acceptance": ["prints help"]}],
        "test_command": "uv run pytest -q",
        **extra,
    }
    r = client.post("/api/projects", json=body)
    assert r.status_code == 201, r.text
    data: dict[str, object] = r.json()
    return data


def test_create_project_writes_files(client: TestClient, tmp_path: Path) -> None:
    """Phase 2 DoD part 1: create a project in the UI → files on disk are correct."""
    detail = _create(client)
    folder = tmp_path / "projects" / "my-cool-idea"
    assert detail["id"] == "my-cool-idea"
    assert detail["path"] == str(folder)
    assert (folder / ".git").is_dir()
    for name in ("project.md", "goals.md", "backlog.md", "decisions.md"):
        assert (folder / ".surplus" / name).is_file()
    assert detail["goals"] == [{"id": "G1", "title": "Ship a CLI", "acceptance": ["prints help"]}]
    cards = client.get("/api/projects").json()
    assert [c["id"] for c in cards] == ["my-cool-idea"]
    assert cards[0]["errors"] == []


def test_duplicate_and_unsafe_create(client: TestClient) -> None:
    _create(client)
    assert client.post("/api/projects", json={"name": "My Cool Idea"}).status_code == 400
    r = client.post("/api/projects", json={"name": "Evil", "mode": "existing", "path": "/etc"})
    assert r.status_code == 400
    assert "system location" in r.json()["detail"]


def test_edit_backlog_via_api(client: TestClient) -> None:
    _create(client)
    detail = client.get("/api/projects/my-cool-idea").json()
    h = detail["docs"]["backlog"]["hash"]
    r = client.post(
        "/api/projects/my-cool-idea/backlog",
        json={"base_hash": h, "title": "Add export", "priority": 1, "size": "S"},
    )
    assert r.status_code == 201
    h2 = r.json()["hash"]
    # Stale hash → 409 conflict, never a silent overwrite.
    assert (
        client.post("/api/projects/my-cool-idea/backlog", json={"base_hash": h, "title": "x"}).status_code
        == 409
    )
    r = client.patch("/api/projects/my-cool-idea/backlog/T-001", json={"base_hash": h2, "done": True})
    assert r.status_code == 200
    tasks = client.get("/api/projects/my-cool-idea").json()["backlog"]
    assert tasks == [
        {
            "id": "T-001",
            "title": "Add export",
            "priority": 1,
            "size": "S",
            "done": True,
            "acceptance": None,
            "flags": [],
            "notes": [],
            "after": [],
            "waits_for": [],
            "waits_for_review": [],
        }
    ]


def _with_proposals(client: TestClient) -> str:
    """T-001 open, T-002..T-004 proposed (T-004 also blocked), T-005 a finished proposal; returns the hash."""
    _create(client)
    doc = client.get("/api/projects/my-cool-idea").json()["docs"]["backlog"]
    text = (
        "# Backlog\n\n- [ ] T-001 (P1) Open\n- [ ] T-002 (P2, ~S, proposed) Two\n  a note\n"
        "- [ ] T-003 (P2, proposed) Three\n- [ ] T-004 (P2, proposed, blocked) Four\n"
        "- [x] T-005 (P2, proposed) Five\n"
    )
    r = client.put(
        "/api/projects/my-cool-idea/docs/backlog", json={"content": text, "base_hash": doc["hash"]}
    )
    assert r.status_code == 200
    return str(r.json()["hash"])


def _backlog_doc(client: TestClient) -> dict[str, str]:
    doc: dict[str, str] = client.get("/api/projects/my-cool-idea").json()["docs"]["backlog"]
    return doc


def test_accept_and_delete_several_proposals(client: TestClient) -> None:
    h = _with_proposals(client)
    url = "/api/projects/my-cool-idea/backlog/proposals"
    r = client.post(url, json={"base_hash": h, "ids": ["T-004", "T-002", "T-004"], "action": "accept"})
    assert r.status_code == 200, r.text
    doc = _backlog_doc(client)
    assert doc["hash"] == r.json()["hash"]
    assert doc["content"] == (
        "# Backlog\n\n- [ ] T-001 (P1) Open\n- [ ] T-002 (P2, ~S) Two\n  a note\n"
        "- [ ] T-003 (P2, proposed) Three\n- [ ] T-004 (P2, blocked) Four\n- [x] T-005 (P2, proposed) Five\n"
    )

    h = client.patch(
        "/api/projects/my-cool-idea/backlog/T-002", json={"base_hash": doc["hash"], "proposed": True}
    ).json()["hash"]
    r = client.post(url, json={"base_hash": h, "ids": ["T-002", "T-003"], "action": "delete"})
    assert r.status_code == 200, r.text
    assert _backlog_doc(client)["content"] == (  # the note goes with its task
        "# Backlog\n\n- [ ] T-001 (P1) Open\n- [ ] T-004 (P2, blocked) Four\n- [x] T-005 (P2, proposed) Five\n"
    )


@pytest.mark.parametrize("action", ["accept", "delete"])
@pytest.mark.parametrize("other", ["T-001", "T-005", "T-099"])  # accepted, finished, gone
def test_deciding_proposals_is_all_or_nothing(client: TestClient, action: str, other: str) -> None:
    h = _with_proposals(client)
    before = _backlog_doc(client)
    url = "/api/projects/my-cool-idea/backlog/proposals"
    r = client.post(url, json={"base_hash": h, "ids": ["T-002", other], "action": action})
    assert r.status_code == 422
    assert other in r.json()["detail"]
    assert client.post(url, json={"base_hash": "old", "ids": ["T-002"], "action": action}).status_code == 409
    assert client.post(url, json={"base_hash": h, "ids": [], "action": action}).status_code == 422
    assert _backlog_doc(client) == before


def test_add_several_tasks_on_top_of_the_newest_backlog(client: TestClient) -> None:
    _with_proposals(client)
    before = _backlog_doc(client)["content"]
    url = "/api/projects/my-cool-idea/backlog/tasks"
    tasks = [
        {"title": " Add  export ", "priority": 1, "size": "S", "acceptance": "exports\nevery row"},
        {"title": "Dark mode"},
    ]
    r = client.post(url, json={"tasks": tasks})
    assert r.status_code == 201, r.text
    assert r.json() == {"ids": ["T-006", "T-007"]}
    assert _backlog_doc(client)["content"] == (
        before
        + "- [ ] T-006 (P1, ~S) Add export — acceptance: exports every row\n- [ ] T-007 (P2) Dark mode\n"
    )


def test_decisions_of_a_planned_feature_reach_each_of_its_tasks(client: TestClient) -> None:
    _create(client)
    url = "/api/projects/my-cool-idea"
    tasks = [{"title": "Read files"}, {"title": "Show them", "after": ["#1"]}]
    decided = [{"question": "Which\nfiles?", "answer": " Only CSV\n## not a heading"}]
    before = client.get(url).json()["docs"]
    for bad in ([{"question": "Which?", "answer": "  "}], decided * 13):
        assert client.post(f"{url}/backlog/tasks", json={"tasks": tasks, "decided": bad}).status_code == 422
    assert client.get(url).json()["docs"] == before

    r = client.post(f"{url}/backlog/tasks", json={"tasks": tasks, "decided": decided})
    assert r.json() == {"ids": ["T-001", "T-002"]}
    found = parse_decisions(client.get(url).json()["docs"]["decisions"]["content"])
    assert len(found) == 1
    # Newer decisions fill the list of a run, but those that name its task come first.
    newer = [Decision(f"later {i}", "Q?", "A", "") for i in range(MAX_DECISIONS)]
    for task in ("T-001", "T-002"):
        first = decision_lines([*found, *newer], task)[0]
        assert first.endswith("· T-001, T-002: Q: Which files? → A: Only CSV ## not a heading")


def test_dependencies_via_api(client: TestClient) -> None:
    _create(client)
    url = "/api/projects/my-cool-idea/backlog"
    # "#n" is the n-th task of the same request, also one that comes later in it.
    drafts = [
        {"title": "Last", "after": ["#3", "#2", "#3"]},
        {"title": "Base"},
        {"title": "Next", "after": ["#2"]},
    ]
    assert client.post(f"{url}/tasks", json={"tasks": drafts}).json() == {"ids": ["T-001", "T-002", "T-003"]}
    doc = _backlog_doc(client)
    assert "- [ ] T-001 (P2, after T-003, T-002) Last\n" in doc["content"]
    tasks = client.get("/api/projects/my-cool-idea").json()["backlog"]
    assert [t["waits_for"] for t in tasks] == [["T-003", "T-002"], [], ["T-002"]]

    def patch(task: str, after: list[str] | None) -> tuple[int, str]:
        r = client.patch(f"{url}/{task}", json={"base_hash": doc["hash"], "after": after})
        return r.status_code, r.json().get("detail", "")

    status, detail = patch("T-002", ["T-001"])
    assert status == 422 and "in a circle" in detail
    assert patch("T-002", ["T-099"]) == (422, "T-002 waits for T-099, but there is no task T-099")
    status, detail = patch("T-002", ["nonsense"])
    assert status == 422 and "not a task id" in detail
    r = client.post(f"{url}/tasks", json={"tasks": [{"title": "x", "after": ["#4"]}]})
    assert r.status_code == 422 and "no task #4" in r.json()["detail"]
    r = client.delete(f"{url}/T-002", params={"base_hash": doc["hash"]})
    assert r.status_code == 422 and "T-001 waits for T-002" in r.json()["detail"]
    assert _backlog_doc(client) == doc  # nothing of this was saved

    assert patch("T-001", None)[0] == 200
    doc = _backlog_doc(client)
    assert "- [ ] T-001 (P2) Last\n" in doc["content"]
    r = client.post(url, json={"base_hash": doc["hash"], "title": "One more", "after": ["T-003"]})
    assert r.status_code == 201
    assert "- [ ] T-004 (P2, after T-003) One more\n" in _backlog_doc(client)["content"]


def test_a_broken_dependency_in_the_file_is_reported_with_its_line(client: TestClient) -> None:
    _create(client)
    doc = _backlog_doc(client)
    text = doc["content"] + "- [ ] T-001 (P2, after T-012) x\n"
    r = client.put(
        "/api/projects/my-cool-idea/docs/backlog", json={"content": text, "base_hash": doc["hash"]}
    )
    assert r.status_code == 422
    assert r.json() == {"detail": "T-001 waits for T-012, but there is no task T-012", "line": 4}


def test_adding_several_tasks_is_all_or_nothing(client: TestClient) -> None:
    _with_proposals(client)
    before = _backlog_doc(client)
    url = "/api/projects/my-cool-idea/backlog/tasks"
    for bad in ({"title": "x — acceptance: y"}, {"title": "  "}, {"title": "x", "priority": 4}):
        assert client.post(url, json={"tasks": [{"title": "Good"}, bad]}).status_code == 422
    assert client.post(url, json={"tasks": []}).status_code == 422
    assert (
        client.post("/api/projects/nope/backlog/tasks", json={"tasks": [{"title": "x"}]}).status_code == 404
    )
    assert _backlog_doc(client) == before


def test_invalid_backlog_write_reports_line(client: TestClient) -> None:
    _create(client)
    doc = client.get("/api/projects/my-cool-idea").json()["docs"]["backlog"]
    r = client.put(
        "/api/projects/my-cool-idea/docs/backlog",
        json={"content": doc["content"] + "- [ ] T-1 (P1) bad\n", "base_hash": doc["hash"]},
    )
    assert r.status_code == 422
    assert r.json()["line"] == 4


def test_settings_patch(client: TestClient) -> None:
    _create(client)
    h = client.get("/api/projects/my-cool-idea").json()["docs"]["project"]["hash"]
    r = client.patch(
        "/api/projects/my-cool-idea/settings", json={"base_hash": h, "status": "paused", "model": "haiku"}
    )
    assert r.status_code == 200
    d = client.get("/api/projects/my-cool-idea").json()
    assert (d["status"], d["model"]) == ("paused", "haiku")


def test_runner_overrides_set_and_reset(client: TestClient) -> None:
    _create(client)
    url = "/api/projects/my-cool-idea"
    h = client.get(url).json()["docs"]["project"]["hash"]
    body = {"base_hash": h, "model": "opus", "effort": "high", "max_five_hour_pct": 90, "max_turns": 80}
    assert client.patch(f"{url}/settings", json=body).status_code == 200
    d = client.get(url).json()
    assert (d["model"], d["effort"], d["max_five_hour_pct"], d["max_turns"]) == ("opus", "high", 90, 80)
    assert "effort: high" in d["docs"]["project"]["content"]
    # Caps above 95% are refused for a project; only a user-approved continuation may go higher.
    h = d["docs"]["project"]["hash"]
    assert client.patch(f"{url}/settings", json={"base_hash": h, "max_five_hour_pct": 99}).status_code == 422
    reset = {"base_hash": h, "reset": ["effort", "max_five_hour_pct"]}
    assert client.patch(f"{url}/settings", json=reset).status_code == 200
    d = client.get(url).json()
    assert (d["effort"], d["max_five_hour_pct"], d["max_turns"]) == (None, None, 80)


def test_feedback_format_defaults_to_automatic(client: TestClient) -> None:
    _create(client)
    url = "/api/projects/my-cool-idea"
    d = client.get(url).json()
    assert d["feedback_format"] == "automatic"
    body = {"base_hash": d["docs"]["project"]["hash"], "feedback_format": "text_only"}
    assert client.patch(f"{url}/settings", json=body).status_code == 200
    d = client.get(url).json()
    assert d["feedback_format"] == "text_only"
    assert "feedback_format: text_only" in d["docs"]["project"]["content"]
    # Other settings leave it alone, and an unknown format is refused.
    body = {"base_hash": d["docs"]["project"]["hash"], "priority": 1}
    assert client.patch(f"{url}/settings", json=body).status_code == 200
    d = client.get(url).json()
    assert d["feedback_format"] == "text_only"
    body = {"base_hash": d["docs"]["project"]["hash"], "feedback_format": "hologram"}
    assert client.patch(f"{url}/settings", json=body).status_code == 422


def test_unknown_project_404(client: TestClient) -> None:
    assert client.get("/api/projects/nope").status_code == 404


def test_assist_uses_cli_reply(client: TestClient) -> None:
    r = client.post("/api/assist/acceptance", json={"name": "X", "goals": ["Ship a CLI"]})
    assert r.status_code == 200
    assert r.json() == {"goals": [{"title": "Ship a CLI", "acceptance": ["prints help", "exits 0"]}]}


def test_assist_prompt_and_reply_parsing() -> None:
    assert "Goals:\n1. A\n2. B" in build_prompt("n", "d", ["A", "B"])
    assert parse_reply('```json\n{"goals": [{"title": "t"}]}\n```')[0].acceptance == []


def test_system_check(client: TestClient) -> None:
    data = client.get("/api/system").json()
    assert set(data) == {"projects_root", "podman", "runner_image", "token", "detail", "reference_limits"}
    assert data["token"] is False  # only presence is ever reported, never the value
    # The wizard checks files before a project exists.
    assert data["reference_limits"]["file_bytes"][".png"] > 0


def test_checking_runs_is_off_until_you_ask(client: TestClient) -> None:
    _create(client)
    url = "/api/projects/my-cool-idea"
    for want in (True, False):
        d = client.get(url).json()
        assert d["check_runs"] is not want
        body = {"base_hash": d["docs"]["project"]["hash"], "check_runs": want}
        assert client.patch(f"{url}/settings", json=body).status_code == 200
    d = client.get(url).json()
    assert d["check_runs"] is False and "check_runs: false" in d["docs"]["project"]["content"]


def test_the_order_is_a_suggestion_until_you_store_it(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _create(client)
    url = "/api/projects/my-cool-idea"
    tasks = [{"title": "Draw a chart"}, {"title": "Read the file"}]
    assert client.post(f"{url}/backlog/tasks", json={"tasks": tasks}).status_code in (200, 201)
    before = client.get(url).json()
    assert before["next_task"] == "T-001" and before["held_by"] == []
    asked: list[str] = []

    async def ask(claude_bin: str, workdir: Path, question: str, model: str, timeout: float) -> str:
        asked.append(question)
        return '{"links": [{"task": "T-001", "after": "T-002", "why": "It draws the file."}]}'

    monkeypatch.setattr("surplus.projects.assist.ask", ask)
    r = client.post(f"{url}/backlog/order")
    link = {"task": "T-001", "after": "T-002", "why": "It draws the file."}
    assert r.json() == {"links": [link], "duplicates": []} and "T-002 (P2) Read the file" in asked[0]
    assert client.get(url).json()["backlog"] == before["backlog"]

    circle = {"links": [link, {"task": "T-002", "after": "T-001"}]}
    assert client.post(f"{url}/backlog/links", json=circle).status_code == 422
    assert client.get(url).json()["backlog"] == before["backlog"]  # all or none
    assert client.post(f"{url}/backlog/links", json={"links": [link]}).status_code == 200
    after = client.get(url).json()
    assert after["backlog"][0]["after"] == ["T-002"] and after["next_task"] == "T-002"


def test_an_unusable_order_is_an_error(client: TestClient) -> None:
    _create(client)  # the fake CLI answers with goals: links and duplicates are then just empty
    assert client.post("/api/projects/my-cool-idea/backlog/order").json() == {"links": [], "duplicates": []}
    client.app.state.settings = Settings(claude_bin="/nonexistent/claude")  # type: ignore[attr-defined]
    assert client.post("/api/projects/my-cool-idea/backlog/order").status_code == 502
    assert client.post("/api/projects/nope/backlog/order").status_code == 404
