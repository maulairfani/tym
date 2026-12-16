"""Application service layer: deterministic mutations + live Telegram card sync."""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import datetime, time, timedelta
from typing import Any

from .config import Settings, get_settings
from .db import Database
from .models import (
    AgendaStats,
    BlockStatus,
    Category,
    DailyLog,
    InboxItem,
    InboxStatus,
    TimeBlock,
)
from .renderer import format_indonesian_date, render_card
from .scheduling import (
    DAY_END_MINUTES,
    DAY_START_MINUTES,
    calculate_free_windows,
    find_conflict,
    find_suggested_slots,
    format_time,
    parse_date,
    parse_time,
    shift_or_resize_interval,
    validate_interval,
)
from .telegram_client import TelegramClient, TelegramError

logger = logging.getLogger(__name__)

CATEGORY_VALUES = tuple(c.value for c in Category)
STATUS_VALUES = tuple(s.value for s in BlockStatus)


def serialize_block(row: dict[str, Any]) -> dict[str, Any]:
    return TimeBlock.model_validate(row).model_dump(mode="json")


def serialize_inbox_item(row: dict[str, Any]) -> dict[str, Any]:
    return InboxItem.model_validate(row).model_dump(mode="json")


def serialize_daily_log(row: dict[str, Any]) -> dict[str, Any]:
    return DailyLog.model_validate(row).model_dump(mode="json")


def error_result(code: str, message: str, **extra: Any) -> dict[str, Any]:
    return {"ok": False, "error": code, "message": message, **extra}


def _format_hours(minutes: int) -> str:
    value = minutes / 60
    text = f"{value:.1f}".rstrip("0").rstrip(".")
    return f"{text}j"


def _agenda_stats(blocks: list[dict[str, Any]]) -> dict[str, int]:
    return AgendaStats(
        total_blocks=len(blocks),
        completed_blocks=sum(1 for b in blocks if b.get("status") == BlockStatus.DONE.value),
        planned_minutes=sum(int(b.get("planned_minutes") or 0) for b in blocks),
        actual_minutes=sum(int(b.get("actual_minutes") or 0) for b in blocks),
    ).model_dump(mode="json")


def card_caption(
    block_date: str,
    blocks: list[dict[str, Any]],
    inbox_count: int,
    is_locked: bool,
) -> str:
    total = len(blocks)
    completed = sum(1 for b in blocks if b.get("status") == "done")
    planned = sum(int(b.get("planned_minutes") or 0) for b in blocks)
    status = "🔒 LOCKED" if is_locked else "📝 DRAFT"
    return (
        f"🗓 *{format_indonesian_date(block_date)}* — {status}\n"
        f"{completed}/{total} blok selesai • {_format_hours(planned)} terjadwal • "
        f"📥 {inbox_count} inbox"
    )


class TymService:
    """High-level operations shared by MCP tools, callbacks, and scheduler."""

    def __init__(
        self,
        db: Database,
        settings: Settings | None = None,
        telegram: TelegramClient | None = None,
        *,
        clock: Callable[[], datetime] | None = None,
    ):
        self.db = db
        self.settings = settings or get_settings()
        self.telegram = telegram or TelegramClient(
            self.settings.telegram_bot_token, self.settings.telegram_chat_id
        )
        self._clock = clock

    # ------------------------------------------------------------------ time
    def now(self) -> datetime:
        if self._clock is not None:
            current = self._clock()
            if current.tzinfo is None:
                return current.replace(tzinfo=self.settings.zone)
            return current.astimezone(self.settings.zone)
        return self.settings.now()

    def today(self) -> str:
        return self.now().date().isoformat()

    def _normalize_date(
        self, value: str | None, *, default_today: bool = False
    ) -> tuple[str | None, dict[str, Any] | None]:
        if value is None or not str(value).strip():
            if default_today:
                return self.today(), None
            return None, error_result("validation_error", "date is required (YYYY-MM-DD)")
        text = str(value).strip()
        try:
            parse_date(text)
        except ValueError as exc:
            return None, error_result("validation_error", str(exc))
        return text, None

    def _validate_block_fields(
        self,
        block_date: str,
        title: str,
        start_time: str,
        end_time: str,
        category: str,
    ) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        normalized_date, error = self._normalize_date(block_date, default_today=True)
        if error:
            return None, error
        clean_title = str(title).strip() if title is not None else ""
        if not clean_title:
            return None, error_result("validation_error", "title must not be empty")
        clean_category = str(category).strip() if category is not None else "work"
        if clean_category not in CATEGORY_VALUES:
            return None, error_result(
                "validation_error",
                f"Invalid category '{category}'. Allowed: {', '.join(CATEGORY_VALUES)}",
            )
        try:
            start_min, end_min = validate_interval(start_time, end_time)
        except ValueError as exc:
            return None, error_result("validation_error", str(exc))
        return (
            {
                "block_date": normalized_date,
                "title": clean_title,
                "category": clean_category,
                "start_time": start_time,
                "end_time": end_time,
                "start_min": start_min,
                "end_min": end_min,
                "planned_minutes": end_min - start_min,
            },
            None,
        )

    def _conflict_result(
        self,
        conflict: dict[str, Any],
        blocks_for_suggestions: list[dict[str, Any]],
        duration_minutes: int,
        requested_start: int,
    ) -> dict[str, Any]:
        return {
            "ok": False,
            "error": "conflict",
            "message": (
                f"Conflicts with '{conflict['title']}' "
                f"({conflict['start_time']}–{conflict['end_time']})"
            ),
            "conflicting_block": serialize_block(conflict),
            "suggested_slots": find_suggested_slots(
                blocks_for_suggestions, duration_minutes, requested_start
            ),
        }

    # ------------------------------------------------------------------ reads
    def get_agenda(self, date: str = "") -> dict[str, Any]:
        day, error = self._normalize_date(date, default_today=True)
        if error:
            return error
        assert day is not None
        blocks = self.db.blocks_for_date(day)
        log = self.db.get_daily_log(day)
        inbox_count = self.db.count_unprocessed_inbox()
        return {
            "ok": True,
            "date": day,
            "is_locked": bool(log["is_locked"]) if log else False,
            "blocks": [serialize_block(b) for b in blocks],
            "free_windows": calculate_free_windows(
                blocks, day_start=DAY_START_MINUTES, day_end=DAY_END_MINUTES
            ),
            "stats": _agenda_stats(blocks),
            "unprocessed_inbox_count": inbox_count,
        }

    def card_snapshot(
        self, block_date: str, now: datetime | None = None
    ) -> dict[str, Any]:
        """Render a card plus the data needed to build captions/keyboards."""
        now_wib = now or self.now()
        blocks = self.db.blocks_for_date(block_date)
        log = self.db.get_daily_log(block_date)
        inbox_items = self.db.list_inbox_items("unprocessed")
        is_locked = bool(log["is_locked"]) if log else False
        png = render_card(
            block_date,
            blocks,
            inbox_count=len(inbox_items),
            is_locked=is_locked,
            now=now_wib,
        )
        return {
            "block_date": block_date,
            "blocks": blocks,
            "blocks_serialized": [serialize_block(b) for b in blocks],
            "daily_log": serialize_daily_log(log) if log else None,
            "is_locked": is_locked,
            "inbox_items": [serialize_inbox_item(i) for i in inbox_items],
            "inbox_count": len(inbox_items),
            "png": png,
            "caption": card_caption(block_date, blocks, len(inbox_items), is_locked),
            "now": now_wib,
        }

    # ----------------------------------------------------------------- writes
    def _create_block_in_conn(
        self, conn: Any, fields: dict[str, Any]
    ) -> dict[str, Any]:
        existing = self.db.blocks_for_date(fields["block_date"], conn=conn)
        conflict = find_conflict(fields["start_min"], fields["end_min"], existing)
        if conflict:
            return self._conflict_result(
                conflict,
                existing,
                fields["planned_minutes"],
                fields["start_min"],
            )
        row = self.db.insert_block(
            block_date=fields["block_date"],
            title=fields["title"],
            category=fields["category"],
            start_time=fields["start_time"],
            end_time=fields["end_time"],
            planned_minutes=fields["planned_minutes"],
            status=BlockStatus.PLANNED.value,
            conn=conn,
        )
        return {"ok": True, "block": serialize_block(row), "block_id": row["id"]}

    async def create_block(
        self,
        date: str,
        title: str,
        start_time: str,
        end_time: str,
        category: str = "work",
        *,
        refresh: bool = True,
    ) -> dict[str, Any]:
        fields, error = self._validate_block_fields(
            date, title, start_time, end_time, category
        )
        if error:
            return error
        assert fields is not None
        with self.db.connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            result = self._create_block_in_conn(conn, fields)
        if result.get("ok") and refresh and fields["block_date"] == self.today():
            await self.refresh_today_card()
        return result

    async def shift_or_resize_block(
        self,
        block_id: int,
        offset_minutes: int = 0,
        new_duration_minutes: int | None = None,
        *,
        refresh: bool = True,
    ) -> dict[str, Any]:
        try:
            block_id_int = int(block_id)
            offset = int(offset_minutes)
            duration = int(new_duration_minutes) if new_duration_minutes is not None else None
        except (TypeError, ValueError):
            return error_result("validation_error", "block_id, offset_minutes and new_duration_minutes must be integers")
        if duration is not None and duration <= 0:
            return error_result("validation_error", "new_duration_minutes must be greater than 0")

        block_date_for_refresh: str | None = None
        with self.db.connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            block = self.db.get_block(block_id_int, conn=conn)
            if block is None:
                return error_result("not_found", f"Block {block_id_int} not found")
            try:
                new_start, new_end = shift_or_resize_interval(
                    block["start_time"],
                    block["end_time"],
                    offset,
                    duration,
                )
            except ValueError as exc:
                return error_result("validation_error", str(exc))
            new_start_min = parse_time(new_start)
            new_end_min = parse_time(new_end)
            blocks = self.db.blocks_for_date(block["block_date"], conn=conn)
            other_blocks = [b for b in blocks if b["id"] != block_id_int]
            conflict = find_conflict(
                new_start_min,
                new_end_min,
                blocks,
                ignore_block_id=block_id_int,
            )
            if conflict:
                return self._conflict_result(
                    conflict,
                    other_blocks,
                    new_end_min - new_start_min,
                    new_start_min,
                )

            fields: dict[str, Any] = {
                "start_time": new_start,
                "end_time": new_end,
                "planned_minutes": new_end_min - new_start_min,
            }
            new_start_dt = datetime.combine(
                parse_date(block["block_date"]),
                time(new_start_min // 60, new_start_min % 60),
                tzinfo=self.settings.zone,
            )
            if (new_start_dt - self.now()).total_seconds() > 600:
                fields["notified_pre"] = 0
            updated = self.db.update_block(block_id_int, fields, conn=conn)
            assert updated is not None
            result = {
                "ok": True,
                "block": serialize_block(updated),
                "block_id": updated["id"],
            }
            block_date_for_refresh = block["block_date"]

        if (
            result.get("ok")
            and refresh
            and block_date_for_refresh == self.today()
        ):
            await self.refresh_today_card()
        return result

    async def update_block_status(
        self,
        block_id: int,
        status: str,
        actual_minutes: int | None = None,
        *,
        refresh: bool = True,
    ) -> dict[str, Any]:
        if status not in STATUS_VALUES:
            return error_result(
                "validation_error",
                f"Invalid status '{status}'. Allowed: {', '.join(STATUS_VALUES)}",
            )
        try:
            block_id_int = int(block_id)
        except (TypeError, ValueError):
            return error_result("validation_error", "block_id must be an integer")
        if actual_minutes is not None:
            try:
                actual_value = int(actual_minutes)
            except (TypeError, ValueError):
                return error_result("validation_error", "actual_minutes must be an integer")
            if actual_value < 0:
                return error_result("validation_error", "actual_minutes must not be negative")
        else:
            actual_value = None

        block_date_for_refresh: str | None = None
        with self.db.connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            block = self.db.get_block(block_id_int, conn=conn)
            if block is None:
                return error_result("not_found", f"Block {block_id_int} not found")
            fields: dict[str, Any] = {"status": status}
            if status == BlockStatus.DONE.value and actual_value is None:
                fields["actual_minutes"] = int(block["planned_minutes"])
            elif actual_value is not None:
                fields["actual_minutes"] = actual_value
            updated = self.db.update_block(block_id_int, fields, conn=conn)
            assert updated is not None
            result = {
                "ok": True,
                "block": serialize_block(updated),
                "block_id": updated["id"],
            }
            block_date_for_refresh = block["block_date"]

        if (
            result.get("ok")
            and refresh
            and block_date_for_refresh == self.today()
        ):
            await self.refresh_today_card()
        return result

    async def mark_block_notified(
        self, block_id: int, notified_pre: int = 1, *, refresh: bool = True
    ) -> dict[str, Any]:
        with self.db.connection() as conn:
            block = self.db.get_block(int(block_id), conn=conn)
            if block is None:
                return error_result("not_found", f"Block {block_id} not found")
            updated = self.db.update_block(
                int(block_id), {"notified_pre": int(notified_pre)}, conn=conn
            )
            assert updated is not None
            result = {"ok": True, "block": serialize_block(updated)}
            block_date = block["block_date"]
        if refresh and block_date == self.today():
            await self.refresh_today_card()
        return result

    async def capture_inbox(self, content: str) -> dict[str, Any]:
        text = str(content).strip() if content is not None else ""
        if not text:
            return error_result("validation_error", "content must not be empty")
        with self.db.connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = self.db.insert_inbox_item(text, conn=conn)
            count = self.db.count_unprocessed_inbox(conn=conn)
        await self.refresh_today_card()
        return {
            "ok": True,
            "id": row["id"],
            "item_id": row["id"],
            "item": serialize_inbox_item(row),
            "unprocessed_count": count,
        }

    def list_inbox(self) -> dict[str, Any]:
        items = self.db.list_inbox_items("unprocessed")
        return {
            "ok": True,
            "items": [serialize_inbox_item(item) for item in items],
            "count": len(items),
            "unprocessed_count": len(items),
        }

    async def triage_inbox(
        self,
        item_id: int,
        action: str,
        target_date: str | None = None,
        start_time: str | None = None,
        end_time: str | None = None,
        category: str = "personal",
        *,
        refresh: bool = True,
    ) -> dict[str, Any]:
        try:
            item_id_int = int(item_id)
        except (TypeError, ValueError):
            return error_result("validation_error", "item_id must be an integer")
        clean_action = str(action).strip().lower() if action is not None else ""
        if clean_action not in ("schedule", "archive"):
            return error_result("validation_error", "action must be 'schedule' or 'archive'")

        if clean_action == "archive":
            with self.db.connection() as conn:
                conn.execute("BEGIN IMMEDIATE")
                item = self.db.get_inbox_item(item_id_int, conn=conn)
                if item is None:
                    return error_result("not_found", f"Inbox item {item_id_int} not found")
                if item["status"] != InboxStatus.UNPROCESSED.value:
                    return error_result(
                        "already_processed",
                        f"Inbox item {item_id_int} is already {item['status']}",
                    )
                updated = self.db.update_inbox_item(
                    item_id_int, {"status": InboxStatus.ARCHIVED.value}, conn=conn
                )
                assert updated is not None
                count = self.db.count_unprocessed_inbox(conn=conn)
            if refresh:
                await self.refresh_today_card()
            return {
                "ok": True,
                "item_id": item_id_int,
                "status": InboxStatus.ARCHIVED.value,
                "item": serialize_inbox_item(updated),
                "unprocessed_count": count,
            }

        # action == schedule
        if not start_time or not end_time:
            return error_result(
                "validation_error",
                "start_time and end_time are required when action is 'schedule'",
            )
        day, error = self._normalize_date(target_date, default_today=True)
        if error:
            return error

        schedule_result: dict[str, Any]
        with self.db.connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            item = self.db.get_inbox_item(item_id_int, conn=conn)
            if item is None:
                return error_result("not_found", f"Inbox item {item_id_int} not found")
            if item["status"] != InboxStatus.UNPROCESSED.value:
                return error_result(
                    "already_processed",
                    f"Inbox item {item_id_int} is already {item['status']}",
                )
            fields, error = self._validate_block_fields(
                day, item["content"], start_time, end_time, category
            )
            if error:
                return error
            assert fields is not None
            schedule_result = self._create_block_in_conn(conn, fields)
            if not schedule_result.get("ok"):
                return schedule_result
            updated_item = self.db.update_inbox_item(
                item_id_int, {"status": InboxStatus.SCHEDULED.value}, conn=conn
            )
            assert updated_item is not None
            count = self.db.count_unprocessed_inbox(conn=conn)
            schedule_result = {
                **schedule_result,
                "item_id": item_id_int,
                "status": InboxStatus.SCHEDULED.value,
                "item": serialize_inbox_item(updated_item),
                "block_id": schedule_result["block"]["id"],
                "unprocessed_count": count,
            }

        if refresh:
            # Inbox count changed for today's card; refresh regardless of target date.
            await self.refresh_today_card()
        return schedule_result

    async def lock_day(
        self, date: str, *, reply_markup: dict | None = None
    ) -> dict[str, Any]:
        day, error = self._normalize_date(date)
        if error:
            return error
        assert day is not None
        locked_blocks: list[dict[str, Any]] = []
        with self.db.connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            self.db.update_daily_log(day, {"is_locked": 1}, conn=conn)
            blocks = self.db.blocks_for_date(day, conn=conn)
            for block in blocks:
                if block["status"] == BlockStatus.PLANNED.value:
                    updated = self.db.update_block(
                        block["id"], {"status": BlockStatus.LOCKED.value}, conn=conn
                    )
                    if updated:
                        locked_blocks.append(serialize_block(updated))
        if day == self.today():
            await self.refresh_today_card(reply_markup=reply_markup)
        return {
            "ok": True,
            "date": day,
            "is_locked": True,
            "locked_count": len(locked_blocks),
            "blocks": locked_blocks,
        }

    async def rollover_day(self, date: str, *, refresh: bool = True) -> dict[str, Any]:
        day, error = self._normalize_date(date)
        if error:
            return error
        assert day is not None
        rolled: list[dict[str, Any]] = []
        with self.db.connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            blocks = self.db.blocks_for_date(day, conn=conn)
            for block in blocks:
                if block["status"] in (
                    BlockStatus.PLANNED.value,
                    BlockStatus.LOCKED.value,
                ):
                    updated = self.db.update_block(
                        block["id"],
                        {"status": BlockStatus.ROLLED_OVER.value},
                        conn=conn,
                    )
                    if updated:
                        rolled.append(serialize_block(updated))
        if refresh and day == self.today():
            await self.refresh_today_card()
        return {
            "ok": True,
            "date": day,
            "rolled_over_count": len(rolled),
            "rolled_over": rolled,
        }

    async def close_day(self, date: str) -> dict[str, Any]:
        day, error = self._normalize_date(date)
        if error:
            return error
        assert day is not None
        log = self.db.update_daily_log(day, {"evening_sent": 1})
        return {"ok": True, "date": day, "daily_log": serialize_daily_log(log)}

    async def schedule_inbox_to_weekend(self) -> dict[str, Any]:
        """Schedule all unprocessed inbox items into 30m slots on next Saturday."""
        now = self.now()
        today_date = now.date()
        days_ahead = (5 - today_date.weekday()) % 7  # 5 = Saturday
        if days_ahead == 0 and (now.hour, now.minute) >= (12, 0):
            days_ahead = 7
        target_date = (today_date + timedelta(days=days_ahead)).isoformat()
        items = self.db.list_inbox_items("unprocessed")
        if not items:
            return {
                "ok": True,
                "target_date": target_date,
                "scheduled_count": 0,
                "scheduled": [],
                "message": "Inbox kosong.",
            }

        earliest = 9 * 60  # start placing weekend inbox items from 09:00
        scheduled: list[dict[str, Any]] = []
        with self.db.connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            for item in items:
                blocks = self.db.blocks_for_date(target_date, conn=conn)
                slot: tuple[int, int] | None = None
                for window in calculate_free_windows(
                    blocks, day_start=DAY_START_MINUTES, day_end=DAY_END_MINUTES
                ):
                    w_start = parse_time(window["start_time"])
                    w_end = parse_time(window["end_time"])
                    candidate = max(w_start, earliest)
                    if w_end - candidate >= 30:
                        slot = (candidate, candidate + 30)
                        break
                if slot is None:
                    break
                start_str = format_time(slot[0])
                end_str = format_time(slot[1])
                title = item["content"].strip()
                if len(title) > 80:
                    title = title[:79].rstrip() + "…"
                row = self.db.insert_block(
                    block_date=target_date,
                    title=title,
                    category=Category.PERSONAL.value,
                    start_time=start_str,
                    end_time=end_str,
                    planned_minutes=30,
                    status=BlockStatus.PLANNED.value,
                    conn=conn,
                )
                updated_item = self.db.update_inbox_item(
                    item["id"], {"status": InboxStatus.SCHEDULED.value}, conn=conn
                )
                scheduled.append(
                    {
                        "item_id": item["id"],
                        "item": serialize_inbox_item(updated_item) if updated_item else None,
                        "block": serialize_block(row),
                    }
                )
            count = self.db.count_unprocessed_inbox(conn=conn)

        if scheduled:
            await self.refresh_today_card()
        return {
            "ok": True,
            "target_date": target_date,
            "scheduled_count": len(scheduled),
            "scheduled": scheduled,
            "unprocessed_count": count,
        }

    # -------------------------------------------------------------- card sync
    async def refresh_today_card(
        self,
        *,
        now: datetime | None = None,
        reply_markup: dict | None = None,
        caption: str | None = None,
    ) -> bool:
        """Re-render today's card and editMessageMedia on the stored card."""
        day = self.today()
        log = self.db.get_daily_log(day)
        if not log or not log.get("card_message_id"):
            return False
        if not self.telegram.configured:
            return False
        snapshot = self.card_snapshot(day, now=now or self.now())
        card_caption_text = caption or snapshot["caption"]
        message_id = int(log["card_message_id"])
        try:
            await self.telegram.edit_message_media(
                message_id,
                snapshot["png"],
                chat_id=self.settings.telegram_chat_id,
                caption=card_caption_text,
                reply_markup=reply_markup,
            )
            return True
        except TelegramError as exc:
            logger.warning("Live card update failed: %s", exc)
            description = (exc.description or "").lower()
            if "message to edit not found" in description or "message_id_invalid" in description:
                # The message was deleted: send a fresh card and remember its id.
                try:
                    message = await self.telegram.send_photo(
                        snapshot["png"],
                        chat_id=self.settings.telegram_chat_id,
                        caption=card_caption_text,
                        reply_markup=reply_markup,
                    )
                    if isinstance(message, dict) and message.get("message_id"):
                        self.db.update_daily_log(
                            day,
                            {"card_message_id": int(message["message_id"])},
                        )
                        return True
                except TelegramError as send_exc:
                    logger.warning("Fallback card send failed: %s", send_exc)
            return False

    async def send_today_card(
        self,
        *,
        reply_markup: dict | None = None,
        caption: str | None = None,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        """Render + send today's card as a new photo and store its message_id."""
        if not self.telegram.configured:
            return error_result("telegram_not_configured", "TELEGRAM_BOT_TOKEN is not set")
        day = self.today()
        snapshot = self.card_snapshot(day, now=now or self.now())
        caption_text = caption or snapshot["caption"]
        message = await self.telegram.send_photo(
            snapshot["png"],
            chat_id=self.settings.telegram_chat_id,
            caption=caption_text,
            reply_markup=reply_markup,
        )
        message_id = message.get("message_id") if isinstance(message, dict) else None
        if message_id is not None:
            self.db.update_daily_log(day, {"card_message_id": int(message_id)})
        return {
            "ok": True,
            "date": day,
            "message_id": message_id,
            "caption": caption_text,
        }
