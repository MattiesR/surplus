"""The Telegram Bot API, the few calls Surplus needs (long polling: no public URL, plan §10.1).

The bot token is part of every request URL. It is a secret (plan §9.3): httpx's own request log is silenced
and errors are logged by type and status only, never with their text, which would carry the URL.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Protocol

import httpx

logging.getLogger("httpx").setLevel(logging.WARNING)  # its INFO lines print the URL, token included

API_BASE = "https://api.telegram.org"
POLL_SECONDS = 50  # long-poll timeout: Telegram holds the request open until a message arrives
MAX_TEXT = 4000  # Telegram allows 4096 characters per message


@dataclass(frozen=True)
class Button:
    text: str
    data: str  # callback data, at most 64 bytes


class TelegramError(Exception):
    """A failed Bot API call. Its text never contains the token."""

    def __init__(self, text: str, status: int | None = None) -> None:
        super().__init__(text)
        self.status = status  # Telegram's HTTP status, or None when it could not be reached


class TelegramApi(Protocol):
    async def get_updates(self, offset: int | None, timeout: int) -> list[dict[str, Any]]: ...

    async def send_message(
        self, chat_id: int, text: str, buttons: list[list[Button]] | None = None
    ) -> int: ...

    async def answer_callback(self, callback_id: str, text: str = "") -> None: ...

    async def set_buttons(self, chat_id: int, message_id: int, buttons: list[list[Button]]) -> None: ...


def keyboard(buttons: list[list[Button]] | None) -> dict[str, Any] | None:
    if not buttons:
        return None
    return {"inline_keyboard": [[{"text": b.text, "callback_data": b.data} for b in row] for row in buttons]}


def clip(text: str) -> str:
    return text if len(text) <= MAX_TEXT else text[: MAX_TEXT - 1] + "…"


class HttpTelegramApi:
    def __init__(self, token: str, client: httpx.AsyncClient | None = None, base: str = API_BASE) -> None:
        self._url = f"{base}/bot{token}"
        self._client = client or httpx.AsyncClient(timeout=httpx.Timeout(POLL_SECONDS + 15, connect=10))

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _call(self, method: str, payload: dict[str, Any], timeout: float | None = None) -> Any:
        try:
            if timeout is None:
                resp = await self._client.post(f"{self._url}/{method}", json=payload)
            else:
                resp = await self._client.post(f"{self._url}/{method}", json=payload, timeout=timeout)
        except httpx.HTTPError as exc:
            raise TelegramError(f"{method}: {type(exc).__name__}") from None
        try:
            body = resp.json()
        except ValueError:
            raise TelegramError(f"{method}: HTTP {resp.status_code}, not JSON", resp.status_code) from None
        if not isinstance(body, dict) or not body.get("ok"):
            desc = str(body.get("description", "")) if isinstance(body, dict) else ""
            raise TelegramError(f"{method}: HTTP {resp.status_code} {desc[:200]}".strip(), resp.status_code)
        return body.get("result")

    async def get_updates(self, offset: int | None, timeout: int) -> list[dict[str, Any]]:
        payload: dict[str, Any] = {"timeout": timeout, "allowed_updates": ["message", "callback_query"]}
        if offset is not None:
            payload["offset"] = offset
        result = await self._call("getUpdates", payload, timeout=timeout + 15)
        return [u for u in result if isinstance(u, dict)] if isinstance(result, list) else []

    async def send_message(self, chat_id: int, text: str, buttons: list[list[Button]] | None = None) -> int:
        payload: dict[str, Any] = {"chat_id": chat_id, "text": clip(text), "disable_web_page_preview": True}
        if (kb := keyboard(buttons)) is not None:
            payload["reply_markup"] = kb
        result = await self._call("sendMessage", payload)
        return int(result.get("message_id", 0)) if isinstance(result, dict) else 0

    async def answer_callback(self, callback_id: str, text: str = "") -> None:
        await self._call("answerCallbackQuery", {"callback_query_id": callback_id, "text": text[:200]})

    async def set_buttons(self, chat_id: int, message_id: int, buttons: list[list[Button]]) -> None:
        """Replace the buttons under a message; an empty list removes them."""
        await self._call(
            "editMessageReplyMarkup",
            {
                "chat_id": chat_id,
                "message_id": message_id,
                "reply_markup": keyboard(buttons) or {"inline_keyboard": []},
            },
        )
