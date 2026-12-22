"""One test message to the paired chat, or the reason why not (`surplus telegram test`, the Phone card)."""

from __future__ import annotations

import asyncio
from collections.abc import Callable

import structlog

from surplus.notify import messages as msg
from surplus.notify.pairing import Paired
from surplus.notify.telegram_api import TelegramApi, TelegramError

log = structlog.get_logger(__name__)

TEST_TIMEOUT = 15.0  # seconds: someone is waiting for the answer, unlike the bot's long poll


class NotSentError(Exception):
    """Why no test message went out, in words for the user. Never contains the token."""

    def __init__(self, reason: str, *, setup: bool) -> None:
        super().__init__(reason)
        self.setup = setup  # True: something is not set up here; False: Telegram did not take the message


async def send_test(
    token: str | None, owner: Paired | None, api_factory: Callable[[str], TelegramApi]
) -> Paired:
    """Send exactly one message (never retried) and return the chat it went to."""
    if not token:
        log.info("telegram.test_not_sent", reason="no token")
        raise NotSentError(
            "no bot token is stored: create a bot with @BotFather, then run `surplus telegram token`",
            setup=True,
        )
    if owner is None:
        log.info("telegram.test_not_sent", reason="not paired")
        raise NotSentError(
            "no chat is paired: run `surplus telegram pair` and send the code to your bot", setup=True
        )
    api = api_factory(token)
    try:
        async with asyncio.timeout(TEST_TIMEOUT):
            await api.send_message(owner.chat_id, msg.TEST_TEXT)
    except TimeoutError:
        log.warning("telegram.test_not_sent", reason="timeout", timeout_s=TEST_TIMEOUT)
        raise NotSentError(
            f"Telegram cannot be reached (no answer within {TEST_TIMEOUT:.0f} seconds)", setup=False
        ) from None
    except TelegramError as exc:
        log.warning("telegram.test_not_sent", reason=str(exc), status=exc.status)
        why = "cannot be reached" if exc.status is None else "refused the message"
        raise NotSentError(f"Telegram {why} ({exc})", setup=False) from None
    finally:
        close = getattr(api, "aclose", None)
        if close is not None:
            await close()
    log.info("telegram.test_sent")
    return owner
