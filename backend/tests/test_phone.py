"""Phone access over Tailscale (ADR 0034): the `tailscale` wrapper, the host check, sign-in and the CLI."""

from __future__ import annotations

import json
import subprocess
from collections.abc import Iterator
from datetime import timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker
from typer.testing import CliRunner

from surplus import desktop, phone
from surplus.api.app import create_app
from surplus.api.auth import CSRF_COOKIE, CSRF_HEADER, load_or_create_token
from surplus.clock import FakeClock
from surplus.config import Paths, Settings
from surplus.preferences import clear_phone_host, get_phone_host, set_phone_host

HOST = "my-pc.tail1234.ts.net"
LOCAL = "http://127.0.0.1:8765"
OURS = {
    "TCP": {"443": {"HTTPS": True}},
    "Web": {f"{HOST}:443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:8765"}}}},
}


class FakeTailscale:
    def __init__(
        self, state: str = "Running", https: bool = True, serve: dict[str, Any] | None = None
    ) -> None:
        self.state, self.https, self.serve = state, https, serve or {}
        self.denied = False
        self.changes: list[list[str]] = []

    def __call__(self, args: list[str]) -> subprocess.CompletedProcess[str]:
        assert "funnel" not in args
        out, err, rc = "", "", 0
        if args == ["status", "--json"]:
            running = self.state == "Running"
            out = json.dumps(
                {
                    "BackendState": self.state,
                    "Self": {"DNSName": f"{HOST}." if running else ""},
                    "CertDomains": [HOST] if self.https else None,
                }
            )
        elif args == ["serve", "status", "--json"]:
            out = json.dumps(self.serve)
        elif self.denied:
            err, rc = "error: Access denied: serve config denied", 1
        else:
            self.changes.append(args)
            self.serve = {} if args[-1] == "off" else OURS
        return subprocess.CompletedProcess(args, rc, out, err)


# --- the wrapper -----------------------------------------------------------------------------------------


def test_serve_on_and_off() -> None:
    ts = FakeTailscale()
    assert phone.serve_on(ts, 8765) == HOST
    assert ts.changes == [["serve", "--bg", "--https=443", "http://127.0.0.1:8765"]]
    assert phone.serve_on(ts, 8765) == HOST and len(ts.changes) == 1  # already on: nothing to change
    assert phone.serve_off(ts, HOST, 8765) and ts.changes[-1] == ["serve", "--https=443", "off"]
    assert not phone.serve_off(ts, HOST, 8765) and len(ts.changes) == 2


@pytest.mark.parametrize(
    ("ts", "says"),
    [
        (FakeTailscale(state="NeedsLogin"), "not logged in"),
        (FakeTailscale(state="Stopped"), "not connected"),
        (FakeTailscale(https=False), "HTTPS is off"),
        (FakeTailscale(serve={"TCP": {"22": {"TCPForward": "x"}}}), "something else"),
        (FakeTailscale(serve={**OURS, "AllowFunnel": {f"{HOST}:443": True}}), "something else"),
    ],
)
def test_serve_on_changes_nothing_when_not_ready(ts: FakeTailscale, says: str) -> None:
    with pytest.raises(phone.PhoneError, match=says):
        phone.serve_on(ts, 8765)
    assert ts.changes == []


def test_no_permission_names_the_fix() -> None:
    ts = FakeTailscale()
    ts.denied = True
    with pytest.raises(phone.PhoneError, match="--operator"):
        phone.serve_on(ts, 8765)


def test_off_leaves_foreign_config_alone() -> None:
    ts = FakeTailscale(
        serve={"Web": {f"{HOST}:443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:3000"}}}}}
    )
    assert not phone.serve_off(ts, HOST, 8765) and ts.changes == []


@pytest.mark.parametrize(
    "bad", ["evil.example", "ts.net", "a.ts.net", "x.y.ts.net.evil.com", "a b.c.ts.net", ""]
)
def test_only_tailscale_names_are_stored(sm: sessionmaker[Session], bad: str) -> None:
    with sm.begin() as s, pytest.raises(ValueError, match="not a Tailscale name"):
        set_phone_host(s, bad)


# --- the server ------------------------------------------------------------------------------------------


@pytest.fixture
def client(paths: Paths, clock: FakeClock) -> Iterator[TestClient]:
    with TestClient(create_app(paths, Settings(), clock, background=False), base_url=f"https://{HOST}") as c:
        yield c


def test_host_is_checked_live(client: TestClient, sm: sessionmaker[Session]) -> None:
    def code(host: str = HOST) -> int:
        return client.get("/api/health", headers={"host": host}).status_code

    assert code() == 421
    with sm.begin() as s:
        set_phone_host(s, HOST)
    assert code() == 200 and code(HOST.upper()) == 200
    assert code("evil.tail1234.ts.net") == 421 and code(f"{HOST}:8765") == 421
    with sm.begin() as s:
        clear_phone_host(s)
    assert code() == 421


def test_phone_sign_in(client: TestClient, sm: sessionmaker[Session], paths: Paths, clock: FakeClock) -> None:
    with sm.begin() as s:
        set_phone_host(s, HOST)
    bearer = {"Authorization": f"Bearer {load_or_create_token(paths.api_token_file)}"}

    def issue(phone: bool) -> str:
        r = client.post(f"{LOCAL}/api/auth/code", params={"phone": phone}, headers=bearer)
        return str(r.json()["code"])

    def redeem(base: str, code: str) -> Any:
        return client.get(f"{base}/auth", params={"code": code}, follow_redirects=False)

    assert client.get("/api/status").status_code == 401
    desk, late = issue(False), issue(True)
    clock.advance(timedelta(minutes=4))
    assert redeem(LOCAL, desk).status_code == 401  # desktop codes still last 60 s
    clock.advance(timedelta(minutes=2))
    assert redeem(f"https://{HOST}", late).status_code == 401

    local = redeem(LOCAL, issue(False))
    assert local.status_code == 303 and "secure" not in str(local.headers.get_list("set-cookie")).lower()
    good = issue(True)
    clock.advance(timedelta(minutes=4))
    r = redeem(f"https://{HOST}", good)
    cookies = r.headers.get_list("set-cookie")
    assert r.status_code == 303 and len(cookies) == 2 and all("Secure" in c for c in cookies)
    assert redeem(f"https://{HOST}", good).status_code == 401  # single use

    assert client.get("/api/status").status_code == 200
    pause = {"duration": "1h"}
    assert client.post("/api/control/pause", json=pause).status_code == 403
    csrf = {CSRF_HEADER: client.cookies.get(CSRF_COOKIE, domain=HOST) or ""}
    assert client.post("/api/control/pause", json=pause, headers=csrf).status_code == 200


# --- the CLI ---------------------------------------------------------------------------------------------


def test_cli_on_link_off(paths: Paths, sm: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch) -> None:
    from surplus.cli import app

    monkeypatch.setenv("SURPLUS_DATA_DIR", str(paths.data_dir))
    monkeypatch.setenv("SURPLUS_CONFIG_DIR", str(paths.config_dir))
    ts = FakeTailscale(state="NeedsLogin")
    monkeypatch.setattr(phone, "run_tailscale", ts)
    monkeypatch.setattr(desktop, "server_up", lambda base: True)
    monkeypatch.setattr(desktop, "login_code", lambda base, token, phone: "one-time" if phone else "")
    cli = CliRunner()

    def stored() -> str | None:
        with sm() as s:
            return get_phone_host(s)

    out = cli.invoke(app, ["phone", "on"])
    assert out.exit_code == 1 and "not logged in" in out.output and stored() is None
    assert cli.invoke(app, ["phone", "link"]).exit_code == 1

    ts.state = "Running"
    out = cli.invoke(app, ["phone", "on"])
    assert out.exit_code == 0 and f"https://{HOST}/auth?code=one-time" in out.output, out.output
    assert load_or_create_token(paths.api_token_file) not in out.output
    assert stored() == HOST
    assert "one-time" in cli.invoke(app, ["phone", "link"]).output
    assert HOST in cli.invoke(app, ["phone", "status"]).output

    ts.denied = True  # even when Tailscale refuses, Surplus itself already says no
    assert cli.invoke(app, ["phone", "off"]).exit_code == 1
    assert stored() is None
