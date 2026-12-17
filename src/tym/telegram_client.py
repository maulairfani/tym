"""Async Telegram Bot API client built on httpx."""

from __future__ import annotations

import json
import logging
import re
from typing import Any

import httpx

logger = logging.getLogger(__name__)

# httpx logs every request URL at INFO level; bot API URLs embed the bot token.
# Keep request logs quiet so tokens never leak into journald/stdout logs.
for _http_logger_name in ("httpx", "httpcore"):
    logging.getLogger(_http_logger_name).setLevel(logging.WARNING)

TELEGRAM_API_BASE = "https://api.telegram.org"


class TelegramError(RuntimeError):
    """Raised when the Telegram Bot API returns an error or is unreachable."""

    def __init__(
        self,
        method: str,
        description: str,
        error_code: int | None = None,
        parameters: dict[str, Any] | None = None,
    ):
        self.method = method
        self.description = description
        self.error_code = error_code
        self.parameters = parameters or {}
        super().__init__(f"Telegram {method} failed ({error_code}): {description}")


def escape_markdown(value: Any) -> str:
    """Escape dynamic text for Telegram legacy Markdown parse mode."""
    text = str(value)
    return re.sub(r"([_*`\[\]\\])", r"\\\1", text)


def _truncate(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


def button(text: str, callback_data: str) -> dict[str, str]:
    return {"text": text, "callback_data": callback_data}


def inline_keyboard(rows: list[list[dict[str, str]] | list[tuple[str, str]]]) -> dict:
    """Build a Telegram InlineKeyboardMarkup payload.

    Accepts rows of pre-built button dicts or ``(text, callback_data)`` pairs.
    """
    keyboard: list[list[dict[str, str]]] = []
    for row in rows:
        built_row: list[dict[str, str]] = []
        for item in row:
            if isinstance(item, dict):
                built_row.append(item)
            else:
                built_row.append(button(item[0], item[1]))
        keyboard.append(built_row)
    return {"inline_keyboard": keyboard}


def empty_keyboard() -> dict:
    return {"inline_keyboard": []}


class TelegramClient:
    """Thin async wrapper around the Telegram Bot API methods Tym needs."""

    def __init__(
        self,
        token: str = "",
        chat_id: str = "",
        *,
        api_base: str = TELEGRAM_API_BASE,
        timeout: float = 30.0,
        http_client: httpx.AsyncClient | None = None,
    ):
        self.token = (token or "").strip()
        self.chat_id = str(chat_id).strip() if chat_id is not None else ""
        self.api_base = api_base.rstrip("/")
        self.timeout = timeout
        self._http = http_client
        self._owns_http = http_client is None

    @property
    def configured(self) -> bool:
        return bool(self.token and self.chat_id)

    def _resolve_chat_id(self, chat_id: int | str | None) -> str:
        resolved = str(chat_id).strip() if chat_id is not None else self.chat_id
        if not resolved:
            raise TelegramError("request", "TELEGRAM_CHAT_ID is not configured")
        return resolved

    async def _get_http(self) -> httpx.AsyncClient:
        if self._http is None or getattr(self._http, "is_closed", False):
            self._http = httpx.AsyncClient(timeout=self.timeout)
            self._owns_http = True
        return self._http

    async def close(self) -> None:
        if self._http is not None and self._owns_http and not self._http.is_closed:
            await self._http.aclose()
        self._http = None

    @staticmethod
    def _encode_value(value: Any) -> str:
        if isinstance(value, bool):
            return "true" if value else "false"
        if isinstance(value, (dict, list)):
            return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
        return str(value)

    async def call(
        self,
        method: str,
        data: dict[str, Any] | None = None,
        files: dict[str, Any] | None = None,
        *,
        timeout: float | None = None,
    ) -> Any:
        """Call a Bot API method and return its ``result``."""
        if not self.token:
            raise TelegramError(method, "TELEGRAM_BOT_TOKEN is not configured")
        payload = {
            key: self._encode_value(value)
            for key, value in (data or {}).items()
            if value is not None
        }
        url = f"{self.api_base}/bot{self.token}/{method}"
        http = await self._get_http()
        try:
            if files:
                response = await http.post(
                    url,
                    data=payload,
                    files=files,
                    timeout=timeout or self.timeout,
                )
            else:
                response = await http.post(
                    url, data=payload, timeout=timeout or self.timeout
                )
        except httpx.HTTPError as exc:
            raise TelegramError(method, f"network error: {exc}") from exc
        try:
            body = response.json()
        except ValueError as exc:
            raise TelegramError(
                method,
                f"invalid JSON response (HTTP {response.status_code})",
            ) from exc
        if not isinstance(body, dict) or not body.get("ok"):
            description = body.get("description", "unknown error") if isinstance(body, dict) else "unknown error"
            error_code = body.get("error_code") if isinstance(body, dict) else response.status_code
            parameters = body.get("parameters") if isinstance(body, dict) else None
            raise TelegramError(method, description, error_code, parameters)
        return body.get("result")

    # ------------------------------------------------------------- messaging
    async def send_message(
        self,
        text: str,
        *,
        chat_id: int | str | None = None,
        reply_markup: dict | None = None,
        parse_mode: str | None = "Markdown",
        disable_web_page_preview: bool = True,
    ) -> dict[str, Any]:
        return await self.call(
            "sendMessage",
            {
                "chat_id": self._resolve_chat_id(chat_id),
                "text": _truncate(text, 4096),
                "parse_mode": parse_mode,
                "reply_markup": reply_markup,
                "disable_web_page_preview": disable_web_page_preview,
            },
        )

    async def edit_message_text(
        self,
        message_id: int,
        text: str,
        *,
        chat_id: int | str | None = None,
        reply_markup: dict | None = None,
        parse_mode: str | None = "Markdown",
    ) -> dict[str, Any]:
        return await self.call(
            "editMessageText",
            {
                "chat_id": self._resolve_chat_id(chat_id),
                "message_id": message_id,
                "text": _truncate(text, 4096),
                "parse_mode": parse_mode,
                "reply_markup": reply_markup,
            },
        )

    async def send_photo(
        self,
        photo: bytes,
        *,
        chat_id: int | str | None = None,
        caption: str | None = None,
        reply_markup: dict | None = None,
        parse_mode: str | None = "Markdown",
        filename: str = "tym-card.png",
    ) -> dict[str, Any]:
        return await self.call(
            "sendPhoto",
            {
                "chat_id": self._resolve_chat_id(chat_id),
                "caption": _truncate(caption, 1024) if caption else None,
                "parse_mode": parse_mode if caption else None,
                "reply_markup": reply_markup,
            },
            files={"photo": (filename, photo, "image/png")},
        )

    async def edit_message_media(
        self,
        message_id: int,
        photo: bytes,
        *,
        chat_id: int | str | None = None,
        caption: str | None = None,
        reply_markup: dict | None = None,
        parse_mode: str | None = "Markdown",
        filename: str = "tym-card.png",
    ) -> dict[str, Any]:
        return await self.call(
            "editMessageMedia",
            {
                "chat_id": self._resolve_chat_id(chat_id),
                "message_id": message_id,
                "media": {"type": "photo", "media": "attach://photo"},
                "caption": _truncate(caption, 1024) if caption else None,
                "parse_mode": parse_mode if caption else None,
                "reply_markup": reply_markup,
            },
            files={"photo": (filename, photo, "image/png")},
        )

    async def edit_message_reply_markup(
        self,
        message_id: int,
        *,
        chat_id: int | str | None = None,
        reply_markup: dict | None = None,
    ) -> dict[str, Any]:
        return await self.call(
            "editMessageReplyMarkup",
            {
                "chat_id": self._resolve_chat_id(chat_id),
                "message_id": message_id,
                "reply_markup": reply_markup if reply_markup is not None else empty_keyboard(),
            },
        )

    async def answer_callback_query(
        self,
        callback_query_id: str,
        *,
        text: str | None = None,
        show_alert: bool = False,
    ) -> bool:
        result = await self.call(
            "answerCallbackQuery",
            {
                "callback_query_id": callback_query_id,
                "text": _truncate(text, 200) if text else None,
                "show_alert": show_alert,
            },
        )
        return bool(result)

    # ------------------------------------------------------------- updating
    async def get_updates(
        self,
        *,
        offset: int | None = None,
        timeout: int = 25,
        allowed_updates: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        result = await self.call(
            "getUpdates",
            {
                "offset": offset,
                "timeout": timeout,
                "allowed_updates": allowed_updates or ["message", "callback_query"],
            },
            timeout=timeout + 10,
        )
        return result or []

    async def set_my_commands(
        self,
        commands: list[dict[str, str] | tuple[str, str]],
        *,
        scope: dict | None = None,
        language_code: str | None = None,
    ) -> bool:
        """Register the Telegram slash-command menu (setMyCommands)."""
        normalized: list[dict[str, str]] = []
        for item in commands:
            if isinstance(item, dict):
                command = str(item.get("command", ""))
                description = str(item.get("description", ""))
            else:
                command = str(item[0])
                description = str(item[1])
            normalized.append(
                {
                    "command": command.lstrip("/").lower(),
                    "description": description,
                }
            )
        result = await self.call(
            "setMyCommands",
            {
                "commands": normalized,
                "scope": scope,
                "language_code": language_code,
            },
        )
        return bool(result)

    async def get_my_commands(
        self,
        *,
        scope: dict | None = None,
        language_code: str | None = None,
    ) -> list[dict[str, str]]:
        result = await self.call(
            "getMyCommands",
            {"scope": scope, "language_code": language_code},
        )
        return result or []

    async def set_webhook(
        self,
        url: str,
        *,
        secret_token: str | None = None,
        allowed_updates: list[str] | None = None,
    ) -> bool:
        result = await self.call(
            "setWebhook",
            {
                "url": url,
                "secret_token": secret_token,
                "allowed_updates": allowed_updates or ["message", "callback_query"],
            },
        )
        return bool(result)

    async def delete_webhook(self) -> bool:
        return bool(await self.call("deleteWebhook"))
