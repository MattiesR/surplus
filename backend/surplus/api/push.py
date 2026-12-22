"""Notifications of the installed app (Web Push, ADR 0035): subscribe a device, or send a test."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from surplus.notify import webpush

router = APIRouter(prefix="/api/push", tags=["push"])


class PushKeyOut(BaseModel):
    public_key: str = Field(description="VAPID application server key (base64url)")


class PushEndpointIn(BaseModel):
    endpoint: str = Field(max_length=2000)


class PushSubscriptionIn(PushEndpointIn):
    p256dh: str = Field(max_length=200)
    auth: str = Field(max_length=100)


class PushOut(BaseModel):
    ok: bool = True


@router.get("")
def push_key(request: Request) -> PushKeyOut:
    key = webpush.load_or_create_key(request.app.state.paths.secrets_file)
    return PushKeyOut(public_key=webpush.b64(webpush.public_bytes(key)))


@router.post("/subscribe")
def subscribe(body: PushSubscriptionIn, request: Request) -> PushOut:
    try:
        sub = webpush.Subscription(body.endpoint, body.p256dh, body.auth)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    with request.app.state.sm.begin() as session:
        webpush.subscribe(session, sub)
    return PushOut()


@router.post("/unsubscribe")
def unsubscribe(body: PushEndpointIn, request: Request) -> PushOut:
    with request.app.state.sm.begin() as session:
        webpush.unsubscribe(session, body.endpoint)
    return PushOut()


@router.post("/test")
async def send_test(request: Request) -> PushOut:
    push: webpush.WebPushNotifier = request.app.state.push
    if not await push.send_test():
        raise HTTPException(502, f"Not sent: {push.last_error or 'no device is subscribed'}")
    return PushOut()
