from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from surplus.api.app import create_app
from surplus.api.auth import CSRF_COOKIE, CSRF_HEADER, load_or_create_token
from surplus.clock import FakeClock
from surplus.collector.limits import parse_get_usage
from surplus.config import Paths, Settings
from surplus.db.models import RunRow
from surplus.domain.models import UsageSnapshot

from conftest import assistant_line, load_fixture

BASE = "http://127.0.0.1:8765"


@pytest.fixture
def client(paths: Paths, clock: FakeClock) -> Iterator[TestClient]:
    payload = load_fixture("probe/get_usage_response.json")["response"]["response"]

    async def fake_probe() -> UsageSnapshot:
        return parse_get_usage(payload, clock.now())

    app = create_app(paths, Settings(), clock, probe=fake_probe, background=False)
    with TestClient(app, base_url=BASE) as c:
        yield c


@pytest.fixture
def authed(client: TestClient, paths: Paths) -> TestClient:
    token = load_or_create_token(paths.api_token_file)
    r = client.get(f"/auth?token={token}", follow_redirects=False)
    assert r.status_code == 303
    return client


def test_health_is_public(client: TestClient) -> None:
    assert client.get("/api/health").json()["status"] == "ok"


def test_api_requires_auth(client: TestClient) -> None:
    assert client.get("/api/status").status_code == 401


def test_bad_token_rejected(client: TestClient) -> None:
    assert client.get("/auth?token=wrong", follow_redirects=False).status_code == 401


def test_dns_rebinding_host_rejected(paths: Paths, clock: FakeClock) -> None:
    app = create_app(paths, Settings(), clock, background=False)
    with TestClient(app, base_url="http://evil.example:8765") as c:
        assert c.get("/api/health").status_code == 421


def test_bearer_token_works(client: TestClient, paths: Paths) -> None:
    token = load_or_create_token(paths.api_token_file)
    r = client.post("/api/probe", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 200


def test_post_requires_csrf(authed: TestClient) -> None:
    body = {"bucket": "seven_day", "used_pct": 34}
    assert authed.post("/api/limits/manual", json=body).status_code == 403
    csrf = authed.cookies[CSRF_COOKIE]
    r = authed.post("/api/limits/manual", json=body, headers={CSRF_HEADER: csrf})
    assert r.status_code == 201
    assert r.json()["resets_at"] is None  # manual readings never carry a reset time


def test_manual_reading_validation(authed: TestClient) -> None:
    csrf = authed.cookies[CSRF_COOKIE]
    r = authed.post(
        "/api/limits/manual", json={"bucket": "seven_day", "used_pct": 140}, headers={CSRF_HEADER: csrf}
    )
    assert r.status_code == 422


def test_status_after_probe(authed: TestClient, paths: Paths, clock: FakeClock) -> None:
    proj = paths.claude_dir / "projects" / "p"
    proj.mkdir(parents=True)
    (proj / "s.jsonl").write_text(assistant_line("m1", ts="2026-11-25T19:30:00Z") + "\n")
    collector = authed.app.state.collector  # type: ignore[attr-defined]
    collector.ingest_once()
    csrf = authed.cookies[CSRF_COOKIE]
    assert authed.post("/api/probe", headers={CSRF_HEADER: csrf}).status_code == 200

    clock.advance(timedelta(minutes=5))
    status = authed.get("/api/status").json()
    buckets = {b["bucket"]: b for b in status["buckets"]}
    assert buckets["five_hour"]["used_pct"] == 12
    assert buckets["five_hour"]["age_seconds"] == 300
    assert status["buckets"][0]["bucket"] == "five_hour"
    assert status["resets_fresh"] is True
    assert status["week_split"] == {"manual": 3.0, "agent": 0.0, "invisible": 0.0}
    assert {s["name"] for s in status["sources"]} >= {"probe", "cc_log"}

    series = authed.get("/api/usage/week").json()
    assert series[0]["start"].startswith("2026-11-22T08:00")
    assert sum(p["manual"] for p in series) == pytest.approx(3.0)


def test_resets_go_stale_after_an_hour(authed: TestClient, clock: FakeClock) -> None:
    csrf = authed.cookies[CSRF_COOKIE]
    authed.post("/api/probe", headers={CSRF_HEADER: csrf})
    clock.advance(timedelta(minutes=61))
    assert authed.get("/api/status").json()["resets_fresh"] is False


def test_spa_fallback_without_build(authed: TestClient) -> None:
    r = authed.get("/some/page")
    assert r.status_code in (200, 503)


def test_week_series_empty_before_any_reading(authed: TestClient) -> None:
    assert authed.get("/api/usage/week").json() == []


def test_pause_and_resume_via_api(authed: TestClient) -> None:
    csrf = {CSRF_HEADER: authed.cookies[CSRF_COOKIE]}
    st = authed.get("/api/control").json()
    assert st["paused"] is False and st["auto_start"] is False and st["checked_at"]
    assert authed.post("/api/control/pause", json={"duration": "4h"}).status_code == 403  # CSRF
    r = authed.post("/api/control/pause", json={"duration": "4h", "reason": "demo"}, headers=csrf)
    assert r.status_code == 200
    body = r.json()
    assert body["paused"] and body["paused_until"] and body["pause_reason"] == "demo"
    assert body["reason"].startswith("paused until")
    bad = authed.post("/api/control/pause", json={"duration": "forever"}, headers=csrf)
    assert bad.status_code == 422
    r = authed.post("/api/control/pause", json={}, headers=csrf)
    assert r.json()["paused_indefinitely"] is True
    assert authed.post("/api/control/resume", headers=csrf).json()["paused"] is False


def test_run_while_active_and_parallel_runs_via_api(authed: TestClient) -> None:
    """ADR 0024: both off/1 by default, set from the dashboard, CSRF-protected, validated."""
    h = {CSRF_HEADER: authed.cookies[CSRF_COOKIE]}
    st = authed.get("/api/control").json()
    assert st["run_while_active"] is False and st["parallel_runs"] == 1 and st["max_parallel_runs"] == 4
    assert authed.post("/api/control/while-active", json={"enabled": True}).status_code == 403
    r = authed.post("/api/control/while-active", json={"enabled": True}, headers=h)
    assert r.status_code == 200 and r.json()["run_while_active"] is True
    r = authed.post("/api/control/parallel", json={"runs": 3}, headers=h)
    assert r.status_code == 200 and r.json()["parallel_runs"] == 3
    assert authed.get("/api/control").json()["parallel_runs"] == 3
    for bad in (0, 5):
        assert authed.post("/api/control/parallel", json={"runs": bad}, headers=h).status_code == 422


def test_control_lists_runs_that_kept_going_while_the_user_worked(
    authed: TestClient, clock: FakeClock
) -> None:
    assert authed.get("/api/control").json()["kept_going"] == []
    now = clock.now()

    def row(task: str, ended: timedelta, seen: datetime | None) -> RunRow:
        return RunRow(
            project_id="demo",
            task_id=task,
            task_title="Add x",
            state="awaiting_feedback",
            model="opus",
            max_turns=10,
            created_at=now - ended,
            ended_at=now - ended,
            updated_at=now,
            kept_going_at=seen,
        )

    seen = now - timedelta(hours=26)
    with authed.app.state.runs.sm.begin() as s:  # type: ignore[attr-defined]
        s.add_all(
            [
                row("T-001", timedelta(hours=25), seen),  # ended too long ago
                row("T-002", timedelta(hours=23), seen),
                row("T-003", timedelta(hours=1), None),  # the user did not work next to it
            ]
        )
    (kept,) = authed.get("/api/control").json()["kept_going"]
    assert (kept["name"], kept["task_id"], kept["state"]) == ("r2", "T-002", "awaiting_feedback")
    assert authed.get("/api/runs/2").json()["kept_going_at"] == kept["kept_going_at"]
    assert authed.get("/api/runs/3").json()["kept_going_at"] is None


def test_reset_message_switch_via_api(authed: TestClient) -> None:
    """ADR 0040: on by default (it only acts for automatic runs, which are opt-in), CSRF-protected."""
    h = {CSRF_HEADER: authed.cookies[CSRF_COOKIE]}
    st = authed.get("/api/control").json()
    assert st["reset_message"] is True and st["reset_message_at"] is None
    assert authed.post("/api/control/reset-message", json={"enabled": False}).status_code == 403
    r = authed.post("/api/control/reset-message", json={"enabled": False}, headers=h)
    assert r.status_code == 200 and r.json()["reset_message"] is False
    assert authed.get("/api/control").json()["reset_message"] is False


def test_forecast_risk_preference(authed: TestClient) -> None:
    assert authed.get("/api/preferences").json()["forecast_risk"] == "cautious"
    h = {CSRF_HEADER: authed.cookies[CSRF_COOKIE]}
    assert authed.put("/api/preferences/forecast-risk", json={"risk": "balanced"}).status_code == 403
    r = authed.put("/api/preferences/forecast-risk", json={"risk": "balanced"}, headers=h)
    assert r.status_code == 200 and r.json()["forecast_risk"] == "balanced"
    assert authed.get("/api/preferences").json()["forecast_risk"] == "balanced"
    assert authed.put("/api/preferences/forecast-risk", json={"risk": "wild"}, headers=h).status_code == 422


def test_weekly_target_preference(authed: TestClient) -> None:
    assert authed.get("/api/preferences").json()["weekly_target"] == 90
    h = {CSRF_HEADER: authed.cookies[CSRF_COOKIE]}
    r = authed.put("/api/preferences/weekly-target", json={"target": 100}, headers=h)
    assert r.status_code == 200 and r.json()["weekly_target"] == 100
    assert authed.get("/api/preferences").json()["weekly_target"] == 100
    assert authed.put("/api/preferences/weekly-target", json={"target": 120}, headers=h).status_code == 422
