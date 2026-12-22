# ruff: noqa: F811 - the run fixtures (`env`) are imported from test_runner_service
"""ntfy pushes (Phase 6, ADR 0032): opt-in, the same messages as Telegram, and the URL never leaks. No network."""

from __future__ import annotations

import json
import stat
from datetime import timedelta
from pathlib import Path

import httpx
import pytest
from structlog.testing import capture_logs
from test_runner_service import Env, env, git_identity, hello_agent, run_to_end  # noqa: F401 - fixtures
from typer.testing import CliRunner

from surplus.collector.service import Collector
from surplus.config import Paths, Settings
from surplus.domain.events import Event
from surplus.inbox import Inbox
from surplus.notify import messages as msg
from surplus.notify.ntfy import HttpNtfyApi, NtfyError, NtfyNotifier, Target, clip_bytes, parse_url
from surplus.secrets import NTFY_URL, parse_env, remove_secret, write_secret

URL = "https://ntfy.sh/surplus-Xq7vK2mP9wLr4tZ8"
SECRET_TOPIC = "surplus-Xq7vK2mP9wLr4tZ8"


class FakeNtfy:
    def __init__(self, fail: bool = False) -> None:
        self.pushes: list[msg.Push] = []
        self.fail = fail
        self.closed = False

    async def publish(self, push: msg.Push) -> None:
        if self.fail:
            raise NtfyError("publish: HTTP 429")
        self.pushes.append(push)

    async def aclose(self) -> None:
        self.closed = True


class Url:
    """The secret as the server sees it: read again before every push."""

    def __init__(self, value: str | None = URL) -> None:
        self.value = value

    def __call__(self) -> str | None:
        return self.value


def make(e: Env, paths: Paths, url: Url | None = None) -> tuple[NtfyNotifier, FakeNtfy, Url, Inbox]:
    url = url or Url()
    api = FakeNtfy()
    inbox = Inbox(e.sm, e.clock, e.bus, e.projects)
    col = Collector(e.sm, paths, Settings(), e.clock, e.bus)
    made: list[str] = []

    def factory(u: str) -> FakeNtfy:
        parse_url(u)  # the real factory refuses bad URLs the same way
        made.append(u)
        return api

    n = NtfyNotifier(e.clock, e.bus, url, e.svc, inbox, e.projects, col, api_factory=factory)
    return n, api, url, inbox


# ------------------------------------------------------------------ pure parts


def test_parse_url_splits_base_and_topic_and_refuses_the_rest() -> None:
    assert parse_url(URL) == Target("https://ntfy.sh", SECRET_TOPIC)
    assert parse_url("https://u:p@push.example:8443/ntfy/alerts/") == Target(
        "https://u:p@push.example:8443/ntfy", "alerts"
    )
    for bad, why in (
        (f"http://ntfy.sh/{SECRET_TOPIC}", "https"),
        ("https://ntfy.sh/", "topic"),
        (f"https://ntfy.sh/{SECRET_TOPIC}?auth=x", "query"),
        ("https://ntfy.sh/a b", "topic"),
        ("https:///topic", "host"),
        ("https://ntfy.sh:99999/topic", "URL"),
        ("ntfy.sh/topic", "https"),
    ):
        with pytest.raises(ValueError, match=why) as info:
            parse_url(bad)
        assert "ntfy.sh/" not in str(info.value) and SECRET_TOPIC not in str(info.value)


def test_pushes_reuse_the_telegram_texts_without_buttons() -> None:
    view = msg.RunView(
        run_id=17,
        project_name="Demo",
        task_id="T-001",
        task_title="Say hello",
        state="awaiting_feedback",
        exit_reason=None,
        tests="pass",
        spent_pct=2.5,
        commits=1,
        trigger="auto",
        summary="Added hello.txt.",
        questions=2,
    )
    p = msg.run_push(view)
    assert p.title == "Surplus · r17 waits for review · Demo"
    assert p.message.startswith(msg.run_text(msg.RunView(**{**view.__dict__, "questions": 0})))
    assert "Questions for you: 2" in p.message and "below" not in p.message and "surplus runs" in p.message
    q = msg.question_push("Demo", 17, "Q1", "Greet in Dutch too?", ("A yes", "B no"), "B")
    assert "• A yes\n• B no" in q.message and "Recommended: B" in q.message and "Inbox" in q.message
    assert q.priority == 4 and "Tap" not in q.message
    assert msg.alert_push(msg.STALE_TEXT).message == msg.STALE_TEXT
    assert clip_bytes("é" * 3000).encode().__len__() <= 4000 and clip_bytes("ok") == "ok"


# ------------------------------------------------------------------ the HTTP client


async def test_http_client_publishes_json_and_never_puts_the_url_in_errors() -> None:
    seen: list[httpx.Request] = []

    def ok(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"id": "abc"})

    api = HttpNtfyApi(URL, httpx.AsyncClient(transport=httpx.MockTransport(ok)))
    await api.publish(msg.Push("Surplus · r1 ✅", "x" * 5000, priority=9, tags=("robot",)))
    assert str(seen[0].url) == "https://ntfy.sh/" and seen[0].method == "POST"
    body = json.loads(seen[0].read())
    assert body["topic"] == SECRET_TOPIC and body["title"] == "Surplus · r1 ✅"
    assert body["priority"] == 5 and body["tags"] == ["robot"] and len(body["message"].encode()) <= 4000

    auth = HttpNtfyApi(
        "https://:tk_secret@push.example/ntfy/alerts", httpx.AsyncClient(transport=httpx.MockTransport(ok))
    )
    await auth.publish(msg.Push("t", "m"))
    assert str(seen[1].url).endswith("push.example/ntfy/") and seen[1].headers["authorization"].startswith(
        "Basic "
    )

    def refused(request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, json={"error": f"forbidden {request.url}"})

    def unreachable(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"cannot reach {request.url}")

    for handler, text in ((refused, "HTTP 403"), (unreachable, "ConnectError")):
        api = HttpNtfyApi(URL, httpx.AsyncClient(transport=httpx.MockTransport(handler)))
        with pytest.raises(NtfyError, match=text) as info:
            await api.publish(msg.Push("t", "m"))
        assert SECRET_TOPIC not in str(info.value) and info.value.__cause__ is None
        await api.aclose()


# ------------------------------------------------------------------ the notifier


async def test_run_report_and_its_open_questions_are_pushed(env: Env, paths: Paths) -> None:
    n, api, _, inbox = make(env, paths)
    env.runtime.agents.append(hello_agent())
    run = await run_to_end(env)
    await n.on_event(Event("run.reported", {"id": run.id, "project_id": "demo"}))
    report, question = api.pushes
    assert report.title == "Surplus · r1 waits for review · Demo"
    assert (
        report.message.startswith("r1 · Demo · T-001 Say hello") and "Questions for you: 1" in report.message
    )
    assert question.title == "Surplus · Demo · r1 Q1" and "Greet in Dutch too?" in question.message
    assert "Recommended: B" in question.message
    assert n.last_ok == env.clock.now() and n.last_error is None

    inbox.answer("demo", run.id, "Q1", "B")  # an answered question is not pushed again
    await n.on_event(Event("run.reported", {"id": run.id, "project_id": "demo"}))
    assert len(api.pushes) == 3 and api.pushes[-1].title.startswith("Surplus · r1")


async def test_alerts_paused_failed_and_idle(env: Env, paths: Paths) -> None:
    n, api, _, _ = make(env, paths)
    await n.on_event(Event("project.paused", {"project_id": "demo", "reason": "3 failed runs in a row"}))
    assert api.pushes[-1].message == msg.paused_text("Demo", "3 failed runs in a row")
    assert api.pushes[-1].priority == 4

    data = {"allowed_now": 17.7, "review": 3, "answer": 0, "proposed": 17, "user_can_unblock": True}
    await n.on_event(Event("dispatcher.idle", {**data, "user_can_unblock": False}))
    assert len(api.pushes) == 1
    await n.on_event(Event("dispatcher.idle", data))
    assert "Agents are idle" in api.pushes[-1].message
    env.clock.advance(timedelta(hours=5))
    await n.on_event(Event("dispatcher.idle", data))
    assert len(api.pushes) == 2  # at most every 6 hours
    env.clock.advance(timedelta(hours=1))
    await n.on_event(Event("dispatcher.idle", data))
    assert len(api.pushes) == 3

    await n.on_event(Event("run.changed", {"id": 1, "state": "running"}))  # not failed: no push
    await n.on_event(Event("usage.updated", {}))
    assert len(api.pushes) == 3


async def test_failed_run_is_pushed(env: Env, paths: Paths) -> None:
    n, api, _, _ = make(env, paths)
    env.runtime.agents.append(hello_agent())
    run = await run_to_end(env)
    await n.on_event(Event("run.changed", {"id": run.id, "state": "failed"}))
    assert api.pushes[-1].message.startswith("❌ r1 · Demo · T-001 Say hello failed")
    assert api.pushes[-1].tags == ("x",)


async def test_stale_readings_alert_once_and_say_when_they_are_back(env: Env, paths: Paths) -> None:
    n, api, _, _ = make(env, paths)
    await n.tick()
    assert api.pushes == []
    env.clock.advance(timedelta(hours=25))
    await n.tick()
    await n.tick()
    assert [p.message for p in api.pushes] == [msg.STALE_TEXT]
    from test_runner_service import add_readings

    add_readings(env.sm, env.clock)
    await n.tick()
    assert api.pushes[-1].message == msg.FRESH_TEXT and api.pushes[-1].priority == 2


async def test_opt_in_url_changes_need_no_restart(env: Env, paths: Paths) -> None:
    url = Url(None)
    n, api, _, _ = make(env, paths, url)
    data = {"id": 1, "state": "failed"}
    await n.on_event(Event("project.paused", {"project_id": "demo"}))
    env.clock.advance(timedelta(hours=25))
    await n.tick()
    assert api.pushes == [] and await n.api() is None and not await n.send_test()  # off: silent

    url.value = URL
    assert await n.send_test() and api.pushes[-1].message == "Test push: ntfy works."

    url.value = f"https://ntfy.sh/{SECRET_TOPIC}-2"  # a new topic: the old client is closed
    await n.on_event(Event("project.paused", {"project_id": "demo"}))
    assert api.closed and len(api.pushes) == 2

    url.value = None
    assert await n.api() is None
    await n.on_event(Event("run.changed", data))
    assert len(api.pushes) == 2


async def test_the_url_is_never_logged(env: Env, paths: Paths) -> None:
    url = Url(f"http://ntfy.sh/{SECRET_TOPIC}")  # refused: plain http
    n, api, _, _ = make(env, paths, url)
    with capture_logs() as logs:
        await n.on_event(Event("project.paused", {"project_id": "demo"}))
        await n.on_event(Event("project.paused", {"project_id": "demo"}))
        url.value = URL
        await n.on_event(Event("project.paused", {"project_id": "demo"}))
        api.fail = True
        await n.on_event(Event("project.paused", {"project_id": "demo"}))
    events = [entry["event"] for entry in logs]
    assert events.count("ntfy.bad_url") == 1  # said once, not on every event
    assert "ntfy.pushed" in events and "ntfy.push_failed" in events
    assert n.last_error == "publish: HTTP 429"
    assert SECRET_TOPIC not in repr(logs) and "ntfy.sh/" not in repr(logs)


# ------------------------------------------------------------------ the secret and the CLI


def test_remove_secret_keeps_other_lines(tmp_path: Path) -> None:
    f = tmp_path / "secrets.env"
    assert not remove_secret(f, NTFY_URL)
    f.write_text("# mine\nCLAUDE_CODE_OAUTH_TOKEN=abc\n")
    write_secret(f, NTFY_URL, URL)
    assert parse_env(f.read_text())[NTFY_URL] == URL
    assert remove_secret(f, NTFY_URL) and not remove_secret(f, NTFY_URL)
    assert parse_env(f.read_text()) == {"CLAUDE_CODE_OAUTH_TOKEN": "abc"} and "# mine" in f.read_text()
    assert stat.S_IMODE(f.stat().st_mode) == 0o600


def test_cli_url_status_off_never_echo_the_url(paths: Paths, monkeypatch: pytest.MonkeyPatch) -> None:
    from surplus.cli import app

    monkeypatch.setenv("SURPLUS_CONFIG_DIR", str(paths.config_dir))
    monkeypatch.setenv("SURPLUS_DATA_DIR", str(paths.data_dir))
    runner = CliRunner()
    assert "off" in runner.invoke(app, ["ntfy", "status"]).output
    monkeypatch.setattr("getpass.getpass", lambda _prompt: f"http://ntfy.sh/{SECRET_TOPIC}")
    bad = runner.invoke(app, ["ntfy", "url"])
    assert bad.exit_code != 0 and "https" in bad.output and SECRET_TOPIC not in bad.output
    monkeypatch.setattr("getpass.getpass", lambda _prompt: URL)
    out = runner.invoke(app, ["ntfy", "url"])
    assert out.exit_code == 0 and SECRET_TOPIC not in out.output
    assert parse_env(paths.secrets_file.read_text())[NTFY_URL] == URL
    assert "on (URL stored)" in runner.invoke(app, ["ntfy", "status"]).output
    assert "off" in runner.invoke(app, ["ntfy", "off"]).output
    assert NTFY_URL not in paths.secrets_file.read_text()
    failed = runner.invoke(app, ["ntfy", "test"])
    assert failed.exit_code == 1 and "No ntfy URL" in failed.output
