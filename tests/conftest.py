"""Shared test fixtures and a recording Telegram fake."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from tym.config import Settings
from tym.db import Database
from tym.service import TymService

WIB = ZoneInfo("Asia/Jakarta")
DEFAULT_NOW = datetime(2026, 12, 16, 10, 0, tzinfo=WIB)  # Wednesday


class FakeTelegram:
    """Async stand-in for TelegramClient that records every API call."""

    def __init__(self, configured: bool = True):
        self._configured = configured
        self.calls: list[dict[str, Any]] = []
        self._message_id = 1000

    @property
    def configured(self) -> bool:
        return self._configured

    def _next_message_id(self) -> int:
        self._message_id += 1
        return self._message_id

    def _record(self, method: str, **kwargs: Any) -> None:
        self.calls.append({"method": method, **kwargs})

    def calls_of(self, method: str) -> list[dict[str, Any]]:
        return [call for call in self.calls if call["method"] == method]

    def last(self, method: str) -> dict[str, Any]:
        matching = self.calls_of(method)
        assert matching, f"No Telegram call recorded for {method}"
        return matching[-1]

    async def send_message(
        self,
        text: str,
        *,
        chat_id: Any = None,
        reply_markup: dict | None = None,
        parse_mode: str | None = "Markdown",
        disable_web_page_preview: bool = True,
    ) -> dict[str, Any]:
        message_id = self._next_message_id()
        self._record(
            "send_message",
            text=text,
            chat_id=chat_id,
            reply_markup=reply_markup,
            parse_mode=parse_mode,
            message_id=message_id,
        )
        return {"message_id": message_id, "chat": {"id": chat_id}, "text": text}

    async def edit_message_text(
        self,
        message_id: int,
        text: str,
        *,
        chat_id: Any = None,
        reply_markup: dict | None = None,
        parse_mode: str | None = "Markdown",
    ) -> dict[str, Any]:
        self._record(
            "edit_message_text",
            message_id=message_id,
            text=text,
            chat_id=chat_id,
            reply_markup=reply_markup,
        )
        return {"message_id": message_id, "text": text}

    async def send_photo(
        self,
        photo: bytes,
        *,
        chat_id: Any = None,
        caption: str | None = None,
        reply_markup: dict | None = None,
        parse_mode: str | None = "Markdown",
        filename: str = "tym-card.png",
    ) -> dict[str, Any]:
        message_id = self._next_message_id()
        self._record(
            "send_photo",
            photo=photo,
            chat_id=chat_id,
            caption=caption,
            reply_markup=reply_markup,
            message_id=message_id,
        )
        return {"message_id": message_id, "chat": {"id": chat_id}}

    async def edit_message_media(
        self,
        message_id: int,
        photo: bytes,
        *,
        chat_id: Any = None,
        caption: str | None = None,
        reply_markup: dict | None = None,
        parse_mode: str | None = "Markdown",
        filename: str = "tym-card.png",
    ) -> dict[str, Any]:
        self._record(
            "edit_message_media",
            message_id=message_id,
            photo=photo,
            chat_id=chat_id,
            caption=caption,
            reply_markup=reply_markup,
        )
        return {"message_id": message_id}

    async def edit_message_reply_markup(
        self,
        message_id: int,
        *,
        chat_id: Any = None,
        reply_markup: dict | None = None,
    ) -> dict[str, Any]:
        self._record(
            "edit_message_reply_markup",
            message_id=message_id,
            chat_id=chat_id,
            reply_markup=reply_markup,
        )
        return {"message_id": message_id}

    async def answer_callback_query(
        self,
        callback_query_id: str,
        *,
        text: str | None = None,
        show_alert: bool = False,
    ) -> bool:
        self._record(
            "answer_callback_query",
            callback_query_id=callback_query_id,
            text=text,
            show_alert=show_alert,
        )
        return True

    async def set_my_commands(
        self,
        commands: list[dict[str, str] | tuple[str, str]],
        *,
        scope: dict | None = None,
        language_code: str | None = None,
    ) -> bool:
        normalized = []
        for item in commands:
            if isinstance(item, dict):
                normalized.append(
                    {
                        "command": str(item.get("command", "")).lstrip("/").lower(),
                        "description": str(item.get("description", "")),
                    }
                )
            else:
                normalized.append(
                    {
                        "command": str(item[0]).lstrip("/").lower(),
                        "description": str(item[1]),
                    }
                )
        self._record(
            "set_my_commands",
            commands=normalized,
            scope=scope,
            language_code=language_code,
        )
        return True

    async def get_my_commands(
        self,
        *,
        scope: dict | None = None,
        language_code: str | None = None,
    ) -> list[dict[str, str]]:
        calls = self.calls_of("set_my_commands")
        return list(calls[-1]["commands"]) if calls else []

    async def get_updates(
        self,
        *,
        offset: int | None = None,
        timeout: int = 25,
        allowed_updates: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        self._record("get_updates", offset=offset, timeout=timeout)
        return []

    async def set_webhook(
        self,
        url: str,
        *,
        secret_token: str | None = None,
        allowed_updates: list[str] | None = None,
    ) -> bool:
        self._record("set_webhook", url=url)
        return True

    async def close(self) -> None:
        self._record("close")


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        _env_file=None,
        telegram_bot_token="test-token",
        telegram_chat_id="12345",
        telegram_mode="polling",
        webhook_base_url="",
        host="127.0.0.1",
        port=8765,
        db_path=str(tmp_path / "tym.db"),
        tz="Asia/Jakarta",
        morning_ping_time="08:00",
        evening_ping_time="21:45",
    )


@pytest.fixture
def db(settings: Settings) -> Database:
    database = Database(settings.db_file())
    database.init_schema()
    return database


@pytest.fixture
def fake_telegram() -> FakeTelegram:
    return FakeTelegram()


@pytest.fixture
def service(
    settings: Settings, db: Database, fake_telegram: FakeTelegram
) -> TymService:
    return TymService(
        db,
        settings,
        fake_telegram,  # type: ignore[arg-type]
        clock=lambda: DEFAULT_NOW,
    )


def set_now(service: TymService, dt: datetime) -> None:
    service._clock = lambda: dt  # noqa: SLF001 - test helper


def callback_update(
    data: str,
    *,
    message_id: int = 555,
    chat_id: int = 12345,
    callback_id: str = "cq-1",
) -> dict[str, Any]:
    return {
        "callback_query": {
            "id": callback_id,
            "data": data,
            "message": {
                "message_id": message_id,
                "chat": {"id": chat_id},
            },
        }
    }


def message_update(text: str, *, chat_id: int = 12345) -> dict[str, Any]:
    return {
        "message": {
            "message_id": 777,
            "chat": {"id": chat_id},
            "text": text,
        }
    }


def make_namespace(**kwargs: Any) -> SimpleNamespace:
    return SimpleNamespace(**kwargs)
