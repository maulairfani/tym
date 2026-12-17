"""Application configuration and timezone helpers.

All dates, timestamps and scheduled triggers use ``Asia/Jakarta`` (WIB, UTC+7)
by default. Every value can be overridden through environment variables or a
``.env`` file at the project root.
"""

from __future__ import annotations

import re
from datetime import date, datetime, time
from functools import lru_cache
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Repository / installation root: <root>/src/tym/config.py -> parents[2]
BASE_DIR = Path(__file__).resolve().parents[2]

_HHMM_RE = re.compile(r"^(?:[01]\d|2[0-3]):[0-5]\d$")


class Settings(BaseSettings):
    """Runtime configuration loaded from environment / ``.env``."""

    model_config = SettingsConfigDict(
        env_file=(str(BASE_DIR / ".env"), ".env"),
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    telegram_bot_token: str = ""
    telegram_chat_id: str = ""
    telegram_mode: Literal["polling", "webhook"] = "polling"
    webhook_base_url: str = ""
    host: str = "127.0.0.1"
    port: int = 8765
    db_path: str = "data/tym.db"
    tz: str = "Asia/Jakarta"
    morning_ping_time: str = "08:00"
    evening_ping_time: str = "21:45"

    # Built-in AI chat (OpenAI-compatible Chat Completions endpoint).
    llm_api_key: str = ""
    llm_base_url: str = "https://opencode.ai/zen/go/v1"
    llm_model: str = "deepseek-v4.1-flash"
    llm_timeout_seconds: float = 60.0
    ai_history_limit: int = 12

    @field_validator("morning_ping_time", "evening_ping_time")
    @classmethod
    def _validate_ping_time(cls, value: str) -> str:
        if not _HHMM_RE.match(value):
            raise ValueError("Ping time must use 24h HH:MM format")
        return value

    @field_validator("telegram_mode", mode="before")
    @classmethod
    def _normalize_mode(cls, value: object) -> object:
        if isinstance(value, str):
            return value.strip().lower()
        return value

    @property
    def zone(self) -> ZoneInfo:
        return ZoneInfo(self.tz)

    def now(self) -> datetime:
        """Current timezone-aware time in the configured timezone."""
        return datetime.now(self.zone)

    def today(self) -> date:
        return self.now().date()

    def today_str(self) -> str:
        return self.today().isoformat()

    def db_file(self) -> Path:
        """Resolve DB_PATH; relative paths are anchored at the project root."""
        path = Path(self.db_path).expanduser()
        if not path.is_absolute():
            path = BASE_DIR / path
        return path

    def morning_ping(self) -> time:
        hour, minute = self.morning_ping_time.split(":")
        return time(int(hour), int(minute))

    def evening_ping(self) -> time:
        hour, minute = self.evening_ping_time.split(":")
        return time(int(hour), int(minute))

    @property
    def bot_configured(self) -> bool:
        return bool(self.telegram_bot_token and self.telegram_chat_id)

    @property
    def llm_configured(self) -> bool:
        return bool(self.llm_api_key.strip() and self.llm_base_url.strip() and self.llm_model.strip())


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()


def reset_settings_cache() -> None:
    """Clear cached settings (used by tests)."""
    get_settings.cache_clear()


def today_wib(settings: Settings | None = None) -> str:
    return (settings or get_settings()).today_str()


def now_wib(settings: Settings | None = None) -> datetime:
    return (settings or get_settings()).now()
