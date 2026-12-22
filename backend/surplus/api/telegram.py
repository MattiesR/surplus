"""Telegram pairing for the dashboard (ADR 0026). The bot token itself is never read or returned here."""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from surplus.config import Paths
from surplus.notify import pairing, ping
from surplus.notify.telegram import TelegramBot
from surplus.secrets import TELEGRAM_TOKEN, has_secret

router = APIRouter(prefix="/api", tags=["telegram"])


class PairedOut(BaseModel):
    name: str
    paired_at: datetime


class TelegramOut(BaseModel):
    token_set: bool = Field(description="TELEGRAM_BOT_TOKEN is in secrets.env")
    connected: bool = Field(description="the last poll of Telegram worked")
    paired: PairedOut | None


class PairCodeOut(BaseModel):
    code: str = Field(description="send `/pair CODE` to the bot; single use")
    expires_at: datetime


class TelegramTestOut(BaseModel):
    sent_to: str = Field(description="the name of the paired chat; may be empty")


def _bot(request: Request) -> TelegramBot:
    bot: TelegramBot = request.app.state.telegram
    return bot


def _out(request: Request) -> TelegramOut:
    paths: Paths = request.app.state.paths
    bot = _bot(request)
    with bot.sm() as session:
        p = pairing.paired(session)
    return TelegramOut(
        token_set=has_secret(paths.secrets_file, TELEGRAM_TOKEN),
        connected=bot.connected,
        paired=None if p is None else PairedOut(name=p.name, paired_at=p.paired_at),
    )


@router.get("/telegram")
def get_telegram(request: Request) -> TelegramOut:
    return _out(request)


@router.post("/telegram/pair")
def pair_code(request: Request) -> PairCodeOut:
    """A new one-time code (10 minutes). Any earlier code stops working."""
    bot = _bot(request)
    with bot.sm.begin() as session:
        code = pairing.issue_code(session, bot.clock.now())
    return PairCodeOut(code=code.code, expires_at=code.expires_at)


@router.delete("/telegram/pair")
def unpair(request: Request) -> TelegramOut:
    bot = _bot(request)
    with bot.sm.begin() as session:
        pairing.unpair(session)
    return _out(request)


@router.post("/telegram/test")
async def send_test(request: Request) -> TelegramTestOut:
    """Send one test message to the paired chat. 409: no token or not paired; 502: Telegram failed."""
    try:
        owner = await _bot(request).send_test()
    except ping.NotSentError as exc:
        raise HTTPException(409 if exc.setup else 502, f"Not sent: {exc}") from None
    return TelegramTestOut(sent_to=owner.name)
