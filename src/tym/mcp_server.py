"""FastMCP server exposing Tym's 7 deterministic scheduling tools to nanobot.

Run over stdio (default)::

    tym-mcp
    # or: python -m tym.mcp_server

Optional HTTP transports: ``TYM_MCP_TRANSPORT=streamable-http`` or ``sse``
(uses FastMCP's host/port settings, default 127.0.0.1:8000).
"""

from __future__ import annotations

import logging
import os
import sys
import threading
from typing import Any

from mcp.server.fastmcp import FastMCP

from . import __version__
from .config import Settings, get_settings
from .db import Database
from .service import TymService
from .telegram_client import TelegramClient

logger = logging.getLogger(__name__)

mcp = FastMCP(
    "tym",
    instructions=(
        "Tym is a deterministic time-blocking planner in Asia/Jakarta (WIB). "
        "Use these tools to read the agenda, create/shift/resize blocks, update "
        "statuses, capture inbox items, and triage them. Never invent block ids "
        "or times: call get_agenda/list_inbox first."
    ),
)
# FastMCP does not take a version argument; set it on the underlying MCP server
# so initialize responses report the Tym version instead of the mcp SDK version.
mcp._mcp_server.version = __version__  # noqa: SLF001

_service: TymService | None = None
_service_lock = threading.Lock()


def build_service(settings: Settings | None = None) -> TymService:
    """Create a fresh service wired to the configured SQLite DB."""
    resolved = settings or get_settings()
    db = Database(resolved.db_file())
    db.init_schema()
    telegram = TelegramClient(
        resolved.telegram_bot_token,
        resolved.telegram_chat_id,
    )
    return TymService(db, resolved, telegram)


def get_service() -> TymService:
    global _service
    if _service is None:
        with _service_lock:
            if _service is None:
                _service = build_service()
    return _service


def set_service(service: TymService | None) -> None:
    """Override the service instance (used by tests and embedding)."""
    global _service
    _service = service


@mcp.tool()
async def get_agenda(date: str = "") -> dict[str, Any]:
    """Return blocks, free windows (07:00–23:00), stats, and inbox count for a date.

    Args:
        date: YYYY-MM-DD in Asia/Jakarta (WIB). Empty string means today in WIB.
    """
    return get_service().get_agenda(date)


@mcp.tool()
async def create_block(
    date: str,
    title: str,
    start_time: str,
    end_time: str,
    category: str = "work",
) -> dict[str, Any]:
    """Create a time block on ``date`` after strict overlap validation.

    Args:
        date: YYYY-MM-DD (WIB).
        title: Block title.
        start_time: HH:MM 24h, within 07:00–23:00.
        end_time: HH:MM 24h, after start_time.
        category: work | deep_work | personal | routine.

    Returns {"ok": true, "block": {...}} or, on conflict, {"ok": false,
    "error": "conflict", "conflicting_block": {...}, "suggested_slots": [...]}.
    """
    return await get_service().create_block(
        date, title, start_time, end_time, category
    )


@mcp.tool()
async def shift_or_resize_block(
    block_id: int,
    offset_minutes: int = 0,
    new_duration_minutes: int | None = None,
) -> dict[str, Any]:
    """Shift a block by offset_minutes and/or set a new duration in minutes.

    Resets notified_pre when the new start is more than 10 minutes in the
    future, validates overlaps (returns conflict + suggested_slots), and
    refreshes today's Telegram card.
    """
    return await get_service().shift_or_resize_block(
        block_id, offset_minutes, new_duration_minutes
    )


@mcp.tool()
async def update_block_status(
    block_id: int,
    status: str,
    actual_minutes: int | None = None,
) -> dict[str, Any]:
    """Set block status: planned | locked | active | done | skipped | rolled_over.

    When status is "done" and actual_minutes is omitted, actual_minutes
    defaults to planned_minutes. Refreshes today's Telegram card.
    """
    return await get_service().update_block_status(block_id, status, actual_minutes)


@mcp.tool()
async def capture_inbox(content: str) -> dict[str, Any]:
    """Capture a thought/task into inbox_items (status=unprocessed).

    Returns the new item id and updated unprocessed inbox count.
    """
    return await get_service().capture_inbox(content)


@mcp.tool()
async def list_inbox() -> dict[str, Any]:
    """List all unprocessed inbox items ordered by created_at ASC."""
    return get_service().list_inbox()


@mcp.tool()
async def triage_inbox(
    item_id: int,
    action: str,
    target_date: str | None = None,
    start_time: str | None = None,
    end_time: str | None = None,
    category: str = "personal",
) -> dict[str, Any]:
    """Triage an inbox item: action="schedule" (needs target_date/times) or "archive".

    For "schedule", creates a block via the same conflict-checked rules; only
    marks the inbox item scheduled if creation succeeds. target_date defaults
    to today (WIB) when omitted.
    """
    return await get_service().triage_inbox(
        item_id,
        action,
        target_date=target_date,
        start_time=start_time,
        end_time=end_time,
        category=category,
    )


def main() -> None:
    """Entrypoint for ``tym-mcp`` / ``python -m tym.mcp_server``."""
    if "--version" in sys.argv[1:] or "-V" in sys.argv[1:]:
        print(f"tym-mcp {__version__}")
        return
    transport = os.getenv("TYM_MCP_TRANSPORT", "stdio").strip().lower()
    if transport not in ("stdio", "sse", "streamable-http"):
        raise SystemExit(f"Unsupported TYM_MCP_TRANSPORT: {transport}")
    if transport != "stdio":
        mcp.settings.host = os.getenv("TYM_MCP_HOST", "127.0.0.1")
        mcp.settings.port = int(os.getenv("TYM_MCP_PORT", "8766"))
        logger.info("Starting Tym MCP %s transport on %s:%s", transport, mcp.settings.host, mcp.settings.port)
    mcp.run(transport=transport)  # type: ignore[arg-type]


if __name__ == "__main__":
    main()
