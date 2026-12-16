"""Service-layer tests: inbox triage, lock/rollover/close, live card sync."""

from __future__ import annotations

from datetime import datetime

import pytest
from conftest import WIB, FakeTelegram, set_now

from tym.service import TymService
from tym.telegram_client import TelegramError

DATE = "2026-12-16"


@pytest.mark.asyncio
async def test_capture_list_and_triage_inbox(service: TymService):
    first = await service.capture_inbox("Beli susu")
    second = await service.capture_inbox("Riset side project")
    assert first["ok"] is True
    assert first["item_id"] == first["id"] == first["item"]["id"]
    assert first["unprocessed_count"] == 1
    assert second["unprocessed_count"] == 2
    assert (await service.capture_inbox("   "))["error"] == "validation_error"

    listing = service.list_inbox()
    assert listing["ok"] is True
    assert [item["id"] for item in listing["items"]] == [first["id"], second["id"]]
    assert listing["count"] == 2

    # Schedule first item -> block created, item marked scheduled
    scheduled = await service.triage_inbox(
        first["item_id"], "schedule", target_date=DATE, start_time="12:00", end_time="12:30"
    )
    assert scheduled["ok"] is True
    assert scheduled["status"] == "scheduled"
    assert scheduled["item"]["status"] == "scheduled"
    assert scheduled["block_id"] == scheduled["block"]["id"]
    assert scheduled["block"]["title"] == "Beli susu"
    assert scheduled["block"]["category"] == "personal"
    assert scheduled["block"]["start_time"] == "12:00"
    assert scheduled["block"]["end_time"] == "12:30"
    assert scheduled["unprocessed_count"] == 1
    assert [item["id"] for item in service.list_inbox()["items"]] == [second["item_id"]]

    # Archive second item
    archived = await service.triage_inbox(second["item_id"], "archive")
    assert archived["ok"] is True
    assert archived["item"]["status"] == "archived"
    assert service.list_inbox()["count"] == 0

    # Already processed item rejected
    again = await service.triage_inbox(first["item_id"], "archive")
    assert again["ok"] is False and again["error"] == "already_processed"
    assert (await service.triage_inbox(999, "archive"))["error"] == "not_found"
    assert (await service.triage_inbox(first["item_id"], "bogus"))["error"] == "validation_error"


@pytest.mark.asyncio
async def test_triage_schedule_conflict_keeps_item_unprocessed(service: TymService):
    existing = await service.create_block(DATE, "Fokus", "09:00", "10:00")
    item = await service.capture_inbox("Tabrak jadwal")
    conflict = await service.triage_inbox(
        item["item_id"], "schedule", target_date=DATE, start_time="09:30", end_time="10:30"
    )
    assert conflict["ok"] is False
    assert conflict["error"] == "conflict"
    assert conflict["conflicting_block"]["id"] == existing["block"]["id"]
    assert 1 <= len(conflict["suggested_slots"]) <= 3
    # Item remains unprocessed, only one block exists
    assert service.list_inbox()["count"] == 1
    assert len(service.db.blocks_for_date(DATE)) == 1

    missing_times = await service.triage_inbox(item["item_id"], "schedule", target_date=DATE)
    assert missing_times["ok"] is False and missing_times["error"] == "validation_error"
    # target_date omitted defaults to today (2026-12-16)
    ok = await service.triage_inbox(
        item["item_id"], "schedule", start_time="12:00", end_time="12:30", category="work"
    )
    assert ok["ok"] is True
    assert ok["block"]["block_date"] == DATE
    assert ok["block"]["category"] == "work"


@pytest.mark.asyncio
async def test_list_inbox_orders_by_created_at_then_id(service: TymService):
    a = await service.capture_inbox("A")
    b = await service.capture_inbox("B")
    c = await service.capture_inbox("C")
    with service.db.connection() as conn:
        conn.execute(
            "UPDATE inbox_items SET created_at = '2026-12-01 00:00:03' WHERE id = ?",
            (a["item_id"],),
        )
        conn.execute(
            "UPDATE inbox_items SET created_at = '2026-12-01 00:00:01' WHERE id = ?",
            (c["item_id"],),
        )
        conn.execute(
            "UPDATE inbox_items SET created_at = '2026-12-01 00:00:02' WHERE id = ?",
            (b["item_id"],),
        )
    listing = service.list_inbox()
    assert [item["id"] for item in listing["items"]] == [c["item_id"], b["item_id"], a["item_id"]]


@pytest.mark.asyncio
async def test_lock_day_and_rollover_day(service: TymService):
    planned = (await service.create_block(DATE, "Planned", "09:00", "10:00"))["block"]
    locked_manual = (await service.create_block(DATE, "Manual Locked", "10:00", "11:00"))["block"]
    done = (await service.create_block(DATE, "Done", "11:00", "12:00"))["block"]
    await service.update_block_status(locked_manual["id"], "locked")
    await service.update_block_status(done["id"], "done")

    locked = await service.lock_day(DATE)
    assert locked["ok"] is True
    assert locked["is_locked"] is True
    assert locked["locked_count"] == 1
    blocks = {b["id"]: b for b in service.db.blocks_for_date(DATE)}
    assert blocks[planned["id"]]["status"] == "locked"
    assert blocks[locked_manual["id"]]["status"] == "locked"
    assert blocks[done["id"]]["status"] == "done"
    assert service.db.get_daily_log(DATE)["is_locked"] == 1

    rolled = await service.rollover_day(DATE)
    assert rolled["ok"] is True
    assert rolled["rolled_over_count"] == 2
    blocks = {b["id"]: b for b in service.db.blocks_for_date(DATE)}
    assert blocks[planned["id"]]["status"] == "rolled_over"
    assert blocks[locked_manual["id"]]["status"] == "rolled_over"
    assert blocks[done["id"]]["status"] == "done"
    assert (await service.rollover_day("bad-date"))["error"] == "validation_error"


@pytest.mark.asyncio
async def test_close_day_marks_evening_sent(service: TymService):
    result = await service.close_day(DATE)
    assert result["ok"] is True
    assert result["daily_log"]["evening_sent"] == 1
    assert (await service.close_day("nope"))["error"] == "validation_error"


@pytest.mark.asyncio
async def test_live_card_sync_on_today_mutations_only(service: TymService, fake_telegram: FakeTelegram):
    service.db.update_daily_log(DATE, {"card_message_id": 4242})
    created = await service.create_block(DATE, "Hari Ini", "09:00", "10:00")
    assert created["ok"] is True
    media_calls = fake_telegram.calls_of("edit_message_media")
    assert len(media_calls) == 1
    call = media_calls[0]
    assert call["message_id"] == 4242
    assert call["chat_id"] == "12345"
    assert call["photo"].startswith(b"\x89PNG")
    assert "LOCKED" not in call["caption"] and "DRAFT" in call["caption"]

    # Future date mutations do not touch today's card
    other = await service.create_block("2026-12-17", "Besok", "09:00", "10:00")
    assert other["ok"] is True
    await service.update_block_status(other["block"]["id"], "done")
    await service.shift_or_resize_block(other["block"]["id"], offset_minutes=15)
    assert len(fake_telegram.calls_of("edit_message_media")) == 1

    # Today's status / shift / inbox mutations all refresh the card
    block_id = created["block"]["id"]
    await service.update_block_status(block_id, "active")
    await service.update_block_status(block_id, "done")
    await service.shift_or_resize_block(block_id, offset_minutes=15)
    await service.capture_inbox("catatan")
    await service.triage_inbox(
        1, "schedule", target_date=DATE, start_time="12:00", end_time="12:30"
    )
    assert len(fake_telegram.calls_of("edit_message_media")) == 6

    # Locking the day re-renders card with LOCKED caption/markup
    await service.lock_day(DATE, reply_markup={"inline_keyboard": []})
    last = fake_telegram.last("edit_message_media")
    assert "LOCKED" in last["caption"]
    assert last["reply_markup"] == {"inline_keyboard": []}


@pytest.mark.asyncio
async def test_no_card_sync_without_card_message_id_or_telegram(
    settings, db, fake_telegram: FakeTelegram
):
    service = TymService(db, settings, fake_telegram, clock=lambda: datetime(2026, 12, 16, 10, 0, tzinfo=WIB))
    await service.create_block(DATE, "No card yet", "09:00", "10:00")
    assert fake_telegram.calls_of("edit_message_media") == []

    unconfigured = FakeTelegram(configured=False)
    service2 = TymService(db, settings, unconfigured, clock=lambda: datetime(2026, 12, 16, 10, 0, tzinfo=WIB))
    service2.db.update_daily_log(DATE, {"card_message_id": 999})
    await service2.create_block(DATE, "No token", "10:00", "11:00")
    assert unconfigured.calls == []


@pytest.mark.asyncio
async def test_live_card_sync_falls_back_to_send_photo_when_message_missing(
    settings, db
):
    class MissingMessageTelegram(FakeTelegram):
        async def edit_message_media(self, message_id, photo, **kwargs):
            self.calls.append({"method": "edit_message_media", "message_id": message_id})
            raise TelegramError("editMessageMedia", "Bad Request: message to edit not found", 400)

    fake = MissingMessageTelegram()
    service = TymService(db, settings, fake, clock=lambda: datetime(2026, 12, 16, 10, 0, tzinfo=WIB))
    service.db.update_daily_log(DATE, {"card_message_id": 123})
    await service.create_block(DATE, "Fallback", "09:00", "10:00")
    sent = fake.calls_of("send_photo")
    assert len(sent) == 1
    new_id = sent[0]["message_id"]
    assert new_id != 123
    assert service.db.get_daily_log(DATE)["card_message_id"] == new_id


@pytest.mark.asyncio
async def test_schedule_inbox_to_weekend(service: TymService, fake_telegram: FakeTelegram):
    service.db.update_daily_log(DATE, {"card_message_id": 700})
    # Saturday 2026-12-19 deep work 08:00–11:00
    await service.create_block("2026-12-19", "Deep Work", "08:00", "11:00", "deep_work")
    await service.capture_inbox("Task satu")
    await service.capture_inbox("Task dua")
    await service.capture_inbox("Task tiga")

    result = await service.schedule_inbox_to_weekend()
    assert result["ok"] is True
    assert result["target_date"] == "2026-12-19"  # Wednesday -> Saturday
    assert result["scheduled_count"] == 3
    assert result["unprocessed_count"] == 0
    times = [(e["block"]["start_time"], e["block"]["end_time"]) for e in result["scheduled"]]
    assert times == [("11:00", "11:30"), ("11:30", "12:00"), ("12:00", "12:30")]
    assert all(e["block"]["category"] == "personal" for e in result["scheduled"])
    assert service.list_inbox()["count"] == 0
    assert fake_telegram.calls_of("edit_message_media")

    # Empty inbox
    empty = await service.schedule_inbox_to_weekend()
    assert empty["scheduled_count"] == 0
    assert empty["message"] == "Inbox kosong."

    # Saturday afternoon rolls to next Saturday
    set_now(service, datetime(2026, 12, 19, 13, 0, tzinfo=WIB))
    after_noon = await service.schedule_inbox_to_weekend()
    assert after_noon["target_date"] == "2026-12-26"
    # Saturday morning uses today
    set_now(service, datetime(2026, 12, 19, 10, 0, tzinfo=WIB))
    morning = await service.schedule_inbox_to_weekend()
    assert morning["target_date"] == "2026-12-19"


@pytest.mark.asyncio
async def test_send_today_card_updates_card_message_id(service: TymService, fake_telegram: FakeTelegram):
    result = await service.send_today_card()
    assert result["ok"] is True
    assert result["date"] == DATE
    sent = fake_telegram.last("send_photo")
    assert sent["photo"].startswith(b"\x89PNG")
    assert result["message_id"] == sent["message_id"]
    log = service.db.get_daily_log(DATE)
    assert log["card_message_id"] == result["message_id"]
