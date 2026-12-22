"""Notifications for the installed app (Web Push, ADR 0035): ntfy's alerts plus finished chat answers.

A closed phone app cannot hold a connection open, so the browser vendor's push service delivers. The text is
encrypted for the device (RFC 8291); the vendor sees only that something was sent, when, and its size.
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import struct
import threading
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import structlog
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from sqlalchemy.orm import Session, sessionmaker

from surplus.clock import Clock
from surplus.collector.service import Collector
from surplus.db.models import SettingRow
from surplus.domain.events import Event, EventBus
from surplus.inbox import Inbox
from surplus.notify import messages as msg
from surplus.notify.ntfy import NtfyError, NtfyNotifier, clip_bytes
from surplus.projects.service import ProjectService
from surplus.runner.service import RunService
from surplus.secrets import VAPID_KEY, read_secret, write_secret

log = structlog.get_logger(__name__)

SUBSCRIPTIONS_KEY = "push_subscriptions"
MAX_DEVICES = 10
MAX_BODY_BYTES = 1500  # phones show a few lines; push services refuse more than 4096 bytes in all
TTL_SECONDS = 24 * 3600
# The server posts to the address a browser gives it, so only the real push services are accepted.
PUSH_HOSTS = (
    ".googleapis.com",
    ".google.com",
    ".push.services.mozilla.com",
    ".push.apple.com",
    ".notify.windows.com",
)
# Push services want a contact here. The user's own address stays private.
CONTACT = "mailto:surplus@example.com"


def b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


@dataclass(frozen=True)
class Subscription:
    endpoint: str
    p256dh: str
    auth: str

    def __post_init__(self) -> None:
        try:
            parts = urlsplit(self.endpoint)
            ok = parts.scheme == "https" and parts.netloc == parts.hostname
            ok = ok and ("." + (parts.hostname or "")).endswith(PUSH_HOSTS)
            ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), unb64(self.p256dh))
            ok = ok and len(unb64(self.auth)) == 16
        except ValueError:
            ok = False
        if not ok:
            raise ValueError("not a push subscription of a known browser")


# ------------------------------------------------------------------ devices


def subscriptions(session: Session) -> list[Subscription]:
    row = session.get(SettingRow, SUBSCRIPTIONS_KEY)
    return [Subscription(**s) for s in json.loads(row.value_json)] if row is not None else []


def _save(session: Session, subs: list[Subscription]) -> None:
    value = json.dumps([asdict(s) for s in subs[-MAX_DEVICES:]])
    session.merge(SettingRow(key=SUBSCRIPTIONS_KEY, value_json=value))


def subscribe(session: Session, sub: Subscription) -> None:
    _save(session, [s for s in subscriptions(session) if s.endpoint != sub.endpoint] + [sub])


def unsubscribe(session: Session, endpoint: str) -> None:
    _save(session, [s for s in subscriptions(session) if s.endpoint != endpoint])


def clear_subscriptions(session: Session) -> None:
    _save(session, [])


# ------------------------------------------------------------------ keys and encryption

_key_lock = threading.Lock()


def load_or_create_key(secrets_file: Path) -> ec.EllipticCurvePrivateKey:
    """The key that proves pushes come from this Surplus (VAPID). Browsers tie subscriptions to it."""
    with _key_lock:
        stored = read_secret(secrets_file, VAPID_KEY)
        if stored:
            return ec.derive_private_key(int.from_bytes(unb64(stored)), ec.SECP256R1())
        key = ec.generate_private_key(ec.SECP256R1())
        write_secret(secrets_file, VAPID_KEY, b64(key.private_numbers().private_value.to_bytes(32)))
        return key


def public_bytes(key: ec.EllipticCurvePrivateKey) -> bytes:
    return key.public_key().public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
    )


def vapid_header(endpoint: str, key: ec.EllipticCurvePrivateKey, now: datetime) -> str:
    """RFC 8292: a short-lived ES256 token for this push service."""
    parts = urlsplit(endpoint)
    claims = {
        "aud": f"{parts.scheme}://{parts.netloc}",
        "exp": int((now + timedelta(hours=12)).timestamp()),
        "sub": CONTACT,
    }
    head = b64(json.dumps({"typ": "JWT", "alg": "ES256"}).encode())
    signed = f"{head}.{b64(json.dumps(claims).encode())}"
    r, s = decode_dss_signature(key.sign(signed.encode(), ec.ECDSA(hashes.SHA256())))
    return f"vapid t={signed}.{b64(r.to_bytes(32) + s.to_bytes(32))}, k={b64(public_bytes(key))}"


def _hkdf(salt: bytes, secret: bytes, info: bytes, length: int) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=length, salt=salt, info=info).derive(secret)


def encrypt(
    text: bytes,
    sub: Subscription,
    salt: bytes | None = None,
    sender: ec.EllipticCurvePrivateKey | None = None,
) -> bytes:
    """RFC 8291 (aes128gcm, one record). `salt` and `sender` are only passed by the RFC's test vector."""
    salt = salt or os.urandom(16)
    sender = sender or ec.generate_private_key(ec.SECP256R1())
    device = unb64(sub.p256dh)
    shared = sender.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), device))
    own = public_bytes(sender)
    secret = _hkdf(unb64(sub.auth), shared, b"WebPush: info\0" + device + own, 32)
    content_key = _hkdf(salt, secret, b"Content-Encoding: aes128gcm\0", 16)
    nonce = _hkdf(salt, secret, b"Content-Encoding: nonce\0", 12)
    header = salt + struct.pack("!IB", 4096, len(own)) + own
    return header + AESGCM(content_key).encrypt(nonce, text + b"\x02", None)


# ------------------------------------------------------------------ sending


class WebPushApi:
    """Sends one push to every subscribed device and forgets devices that unsubscribed."""

    def __init__(
        self,
        sm: sessionmaker[Session],
        secrets_file: Path,
        clock: Clock,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.sm, self.secrets_file, self.clock = sm, secrets_file, clock
        self._client = client or httpx.AsyncClient(timeout=httpx.Timeout(20, connect=10))

    async def aclose(self) -> None:
        await self._client.aclose()

    def _load(self) -> tuple[list[Subscription], ec.EllipticCurvePrivateKey]:
        with self.sm() as session:
            return subscriptions(session), load_or_create_key(self.secrets_file)

    def _forget(self, endpoint: str) -> None:
        with self.sm.begin() as session:
            unsubscribe(session, endpoint)

    async def publish(self, push: msg.Push) -> None:
        subs, key = await asyncio.to_thread(self._load)
        body = json.dumps(
            {"title": push.title[:200], "body": clip_bytes(push.message, MAX_BODY_BYTES), "url": push.url},
            ensure_ascii=False,
        ).encode()
        results = await asyncio.gather(*(self._send(s, key, body, push.priority >= 4) for s in subs))
        if not any(r is None for r in results):
            raise NtfyError("; ".join(r for r in results if r) or "no device is subscribed")

    async def _send(
        self, sub: Subscription, key: ec.EllipticCurvePrivateKey, body: bytes, urgent: bool
    ) -> str | None:
        """None when the push service took it, else why not (without the address: it is a secret)."""
        headers = {
            "Authorization": vapid_header(sub.endpoint, key, self.clock.now()),
            "Content-Encoding": "aes128gcm",
            "Content-Type": "application/octet-stream",
            "TTL": str(TTL_SECONDS),
            "Urgency": "high" if urgent else "normal",
        }
        try:
            resp = await self._client.post(sub.endpoint, content=encrypt(body, sub), headers=headers)
        except httpx.HTTPError as exc:
            error = type(exc).__name__
        else:
            if resp.is_success:
                return None
            error = f"HTTP {resp.status_code}"
            if resp.status_code in (404, 410):  # the app was removed or notifications were turned off
                await asyncio.to_thread(self._forget, sub.endpoint)
        log.warning("webpush.device_failed", host=urlsplit(sub.endpoint).hostname, error=error)
        return error


class WebPushNotifier(NtfyNotifier):
    """ntfy's events and texts, sent to the installed app. On while at least one device is subscribed."""

    channel = "webpush"

    def __init__(
        self,
        sm: sessionmaker[Session],
        secrets_file: Path,
        clock: Clock,
        bus: EventBus,
        runs: RunService,
        inbox: Inbox,
        projects: ProjectService,
        collector: Collector,
    ) -> None:
        def on() -> str | None:
            with sm() as session:
                return "on" if subscriptions(session) else None

        def factory(_: str) -> WebPushApi:
            return WebPushApi(sm, secrets_file, clock)

        super().__init__(clock, bus, on, runs, inbox, projects, collector, api_factory=factory)

    async def on_event(self, event: Event) -> None:
        if event.type != "chat.unseen":
            return await super().on_event(event)
        try:
            push = msg.Push("Surplus answered", str(event.data["text"]), priority=4, url="/?chat=1")
            await self._push(push, "chat.unseen")
        except Exception:
            log.exception("webpush.event_failed", type=event.type)
