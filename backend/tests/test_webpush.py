# ruff: noqa: F811 - the run fixtures (`env`) are imported from test_runner_service
"""Notifications of the installed app (Web Push, ADR 0035). No network."""

from __future__ import annotations

import json
from collections.abc import Iterator

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
from cryptography.hazmat.primitives.hashes import SHA256
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker
from test_runner_service import Env, env, git_identity, hello_agent, run_to_end  # noqa: F401 - fixtures

from surplus.api.app import create_app
from surplus.api.auth import CSRF_COOKIE, CSRF_HEADER, load_or_create_token
from surplus.clock import FakeClock
from surplus.collector.service import Collector
from surplus.config import Paths, Settings
from surplus.domain.events import Event
from surplus.inbox import Inbox
from surplus.notify import messages as msg
from surplus.notify import webpush as wp
from surplus.notify.ntfy import NtfyError

# RFC 8291, appendix A
RFC_SUB = wp.Subscription(
    "https://fcm.googleapis.com/fcm/send/one",
    "BCVxsr7N_eNgVRqvHtD0zTZsEc6-VV-JvLexhqUzORcxaOzi6-AYWXvTBHm4bjyPjs7Vd8pZGH6SRpkNtoIAiw4",
    "BTBZMqHH6r4Tts7J_aSIgg",
)
OTHER = wp.Subscription("https://web.push.apple.com/two", RFC_SUB.p256dh, RFC_SUB.auth)


def test_encryption_matches_the_rfc_example() -> None:
    sender = ec.derive_private_key(
        int.from_bytes(wp.unb64("yfWPiYE-n46HLnH0KqZOF1fJJU3MYrct3AELtAQ-oRw")), ec.SECP256R1()
    )
    out = wp.encrypt(
        b"When I grow up, I want to be a watermelon", RFC_SUB, wp.unb64("DGv6ra1nlYgDCS1FRnbzlw"), sender
    )
    assert wp.b64(out) == (
        "DGv6ra1nlYgDCS1FRnbzlwAAEABBBP4z9KsN6nGRTbVYI_c7VJSPQTBtkgcy27mlmlMoZIIgDll6e3vCYLocInmYWAmS6Tlz"
        "AC8wEqKK6PBru3jl7A_yl95bQpu6cVPTpK4Mqgkf1CXztLVBSt2Ks3oZwbuwXPXLWyouBWLVWGNWQexSgSxsj_Qulcy4a-fN"
    )


def test_vapid_token_is_signed_for_the_push_service(paths: Paths, clock: FakeClock) -> None:
    key = wp.load_or_create_key(paths.secrets_file)
    again = wp.load_or_create_key(paths.secrets_file)
    assert wp.public_bytes(key) == wp.public_bytes(again)
    assert paths.secrets_file.stat().st_mode & 0o777 == 0o600
    token = wp.vapid_header(RFC_SUB.endpoint, key, clock.now()).split("t=")[1].split(",")[0]
    head, claims, sig = token.split(".")
    raw = wp.unb64(sig)
    der = encode_dss_signature(int.from_bytes(raw[:32]), int.from_bytes(raw[32:]))
    key.public_key().verify(der, f"{head}.{claims}".encode(), ec.ECDSA(SHA256()))
    assert json.loads(wp.unb64(claims))["aud"] == "https://fcm.googleapis.com"


@pytest.mark.parametrize(
    "endpoint",
    [
        "http://fcm.googleapis.com/x",
        "https://127.0.0.1/x",
        "https://evil.example/x",
        "https://evilgoogleapis.com/x",
        "https://fcm.googleapis.com:8443/x",
        "https://fcm.googleapis.com@evil.example/x",
    ],
)
def test_only_real_push_services_are_accepted(endpoint: str) -> None:
    with pytest.raises(ValueError, match="known browser"):
        wp.Subscription(endpoint, RFC_SUB.p256dh, RFC_SUB.auth)


async def test_publish_reaches_every_device_and_forgets_removed_ones(
    sm: sessionmaker[Session], paths: Paths, clock: FakeClock
) -> None:
    status = {"fcm.googleapis.com": 201, "web.push.apple.com": 410}
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(status[request.url.host])

    with sm.begin() as s:
        for sub in (RFC_SUB, OTHER, RFC_SUB):
            wp.subscribe(s, sub)
        assert len(wp.subscriptions(s)) == 2
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    api = wp.WebPushApi(sm, paths.secrets_file, clock, client)
    await api.publish(msg.Push("t", "é" * 5000, priority=4))
    assert len(seen) == 2 and all(len(r.content) <= 4096 and r.headers["Urgency"] == "high" for r in seen)
    with sm() as s:
        assert wp.subscriptions(s) == [RFC_SUB]
    status["fcm.googleapis.com"] = 500
    with pytest.raises(NtfyError, match="HTTP 500") as info:
        await api.publish(msg.Push("t", "x"))
    assert "send/one" not in str(info.value)
    await api.aclose()


class FakeApi:
    def __init__(self) -> None:
        self.pushes: list[msg.Push] = []

    async def publish(self, push: msg.Push) -> None:
        self.pushes.append(push)

    async def aclose(self) -> None:
        pass


async def test_notifier_sends_reports_and_unseen_answers_only_when_subscribed(env: Env, paths: Paths) -> None:
    inbox = Inbox(env.sm, env.clock, env.bus, env.projects)
    col = Collector(env.sm, paths, Settings(), env.clock, env.bus)
    n = wp.WebPushNotifier(env.sm, paths.secrets_file, env.clock, env.bus, env.svc, inbox, env.projects, col)
    api = FakeApi()
    n.api_factory = lambda _: api
    answer = Event("chat.unseen", {"turn_id": "t", "text": "Because."})
    await n.on_event(answer)
    assert api.pushes == []
    with env.sm.begin() as s:
        wp.subscribe(s, RFC_SUB)
    await n.on_event(answer)
    assert (api.pushes[0].message, api.pushes[0].url) == ("Because.", "/?chat=1")
    env.runtime.agents.append(hello_agent())
    row = await run_to_end(env)
    await n.on_event(Event("run.reported", {"id": row.id}))
    assert api.pushes[1].url == f"/review/{row.id}"


@pytest.fixture
def client(paths: Paths, clock: FakeClock) -> Iterator[TestClient]:
    app = create_app(paths, Settings(), clock, background=False)
    with TestClient(app, base_url="http://127.0.0.1:8765") as c:
        assert c.get("/api/push").status_code == 401
        c.get(f"/auth?token={load_or_create_token(paths.api_token_file)}", follow_redirects=False)
        c.headers[CSRF_HEADER] = c.cookies[CSRF_COOKIE]
        yield c


def test_api_subscribe_and_unsubscribe(client: TestClient, sm: sessionmaker[Session]) -> None:
    assert len(wp.unb64(client.get("/api/push").json()["public_key"])) == 65
    body = {"endpoint": RFC_SUB.endpoint, "p256dh": RFC_SUB.p256dh, "auth": RFC_SUB.auth}
    assert (
        client.post("/api/push/subscribe", json={**body, "endpoint": "https://10.0.0.1/"}).status_code == 422
    )
    assert client.post("/api/push/subscribe", json=body).status_code == 200
    with sm() as s:
        assert wp.subscriptions(s) == [RFC_SUB]
    assert client.post("/api/push/unsubscribe", json=body).status_code == 200
    with sm() as s:
        assert wp.subscriptions(s) == []
    assert client.post("/api/push/test").status_code == 502
