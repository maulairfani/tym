"""Inline callback router and slash command tests."""

from __future__ import annotations

from datetime import datetime

import pytest
from conftest import WIB, FakeTelegram, callback_update, message_update, set_now

from tym.callbacks import (
    build_now_message,
    format_inbox_list,
    handle_callback,
    handle_slash_command,
    process_update,
)
from tym.service import TymService

DATE = "2026-12-16"


def _button_callbacks(reply_markup: dict | None) -> list[str]:
    if not reply_markup:
        return []
    return [
        btn["callback_data"]
        for row in reply_markup.get("inline_keyboard", [])
        for btn in row
    ]


@pytest.mark.asyncio
async def test_block_start_done_snooze_trim_skip_callbacks(
    service: TymService, fake_telegram: FakeTelegram
):
    service.db.update_daily_log(DATE, {"card_message_id": 500})
    created = (await service.create_block(DATE, "Fokus Kerja (Blok 1)", "09:00", "10:00"))["block"]
    block_id = created["id"]
    fake_telegram.calls.clear()

    # start
    result = await handle_callback(callback_update(f"blk:start:{block_id}", message_id=555), service)
    assert result["ok"] is True
    assert service.db.get_block(block_id)["status"] == "active"
    answer = fake_telegram.last("answer_callback_query")
    assert "dimulai" in answer["text"]
    edit = fake_telegram.last("edit_message_text")
    assert edit["message_id"] == 555
    assert edit["text"] == "▶️ Sedang berjalan: *Fokus Kerja (Blok 1)* (09:00–10:00)"
    assert _button_callbacks(edit["reply_markup"]) == [f"blk:done:{block_id}"]
    media = fake_telegram.last("edit_message_media")
    assert media["message_id"] == 500  # live main card refreshed
    assert len(fake_telegram.calls_of("answer_callback_query")) == 1

    # done (default actual_minutes = planned_minutes)
    result = await handle_callback(callback_update(f"blk:done:{block_id}", message_id=555), service)
    assert result["ok"] is True
    block = service.db.get_block(block_id)
    assert block["status"] == "done"
    assert block["actual_minutes"] == 60
    edit = fake_telegram.last("edit_message_text")
    assert edit["text"] == "✅ Selesai: *Fokus Kerja (Blok 1)*"
    assert edit["reply_markup"] == {"inline_keyboard": []}
    assert fake_telegram.calls_of("edit_message_media")[-1]["message_id"] == 500
    assert len(fake_telegram.calls_of("answer_callback_query")) == 2


@pytest.mark.asyncio
async def test_snooze_conflict_alerts_and_does_not_edit_nudge(
    service: TymService, fake_telegram: FakeTelegram
):
    service.db.update_daily_log(DATE, {"card_message_id": 500})
    a = (await service.create_block(DATE, "A", "09:00", "10:00"))["block"]
    await service.create_block(DATE, "B", "10:10", "11:00")
    fake_telegram.calls.clear()

    result = await handle_callback(callback_update(f"blk:snooze15:{a['id']}"), service)
    assert result["ok"] is False
    assert result["error"] == "conflict"
    alert = fake_telegram.last("answer_callback_query")
    assert alert["show_alert"] is True
    assert "Tidak bisa snooze" in alert["text"]
    assert "B" in alert["text"]
    assert fake_telegram.calls_of("edit_message_text") == []
    assert fake_telegram.calls_of("edit_message_media") == []
    block = service.db.get_block(a["id"])
    assert block["start_time"] == "09:00" and block["end_time"] == "10:00"


@pytest.mark.asyncio
async def test_snooze_success_trim45_and_skip_callbacks(
    service: TymService, fake_telegram: FakeTelegram
):
    service.db.update_daily_log(DATE, {"card_message_id": 500})
    a = (await service.create_block(DATE, "A", "12:00", "13:00"))["block"]
    b = (await service.create_block(DATE, "B", "14:00", "15:00"))["block"]
    c = (await service.create_block(DATE, "C", "16:00", "17:00"))["block"]
    fake_telegram.calls.clear()

    # snooze +15
    result = await handle_callback(callback_update(f"blk:snooze15:{a['id']}", message_id=600), service)
    assert result["ok"] is True
    block = service.db.get_block(a["id"])
    assert (block["start_time"], block["end_time"]) == ("12:15", "13:15")
    edit = fake_telegram.last("edit_message_text")
    assert edit["message_id"] == 600
    assert "12:15–13:15" in edit["text"] and "*A*" in edit["text"]
    assert _button_callbacks(edit["reply_markup"]) == [
        f"blk:start:{a['id']}",
        f"blk:snooze15:{a['id']}",
        f"blk:trim45:{a['id']}",
        f"blk:skip:{a['id']}",
    ]
    assert fake_telegram.last("edit_message_media")["message_id"] == 500
    assert len(fake_telegram.calls_of("answer_callback_query")) == 1

    # trim to 45m
    result = await handle_callback(callback_update(f"blk:trim45:{b['id']}", message_id=601), service)
    assert result["ok"] is True
    block = service.db.get_block(b["id"])
    assert (block["start_time"], block["end_time"]) == ("14:00", "14:45")
    assert block["planned_minutes"] == 45
    edit = fake_telegram.last("edit_message_text")
    assert edit["message_id"] == 601
    assert "45m" in edit["text"] and "14:00–14:45" in edit["text"]
    assert fake_telegram.last("edit_message_media")["message_id"] == 500

    # skip
    result = await handle_callback(callback_update(f"blk:skip:{c['id']}", message_id=602), service)
    assert result["ok"] is True
    assert service.db.get_block(c["id"])["status"] == "skipped"
    edit = fake_telegram.last("edit_message_text")
    assert edit["text"] == "⏭️ Di-skip: *C*"
    assert edit["reply_markup"] == {"inline_keyboard": []}
    assert fake_telegram.last("edit_message_media")["message_id"] == 500


@pytest.mark.asyncio
async def test_block_callback_errors_alert(service: TymService, fake_telegram: FakeTelegram):
    result = await handle_callback(callback_update("blk:start:9999"), service)
    assert result["ok"] is False
    alert = fake_telegram.last("answer_callback_query")
    assert alert["show_alert"] is True
    assert "not found" in alert["text"]

    result = await handle_callback(callback_update("blk:bogus:1"), service)
    assert result["ok"] is False
    assert fake_telegram.last("answer_callback_query")["text"] == "Aksi blok tidak dikenal"

    result = await handle_callback(callback_update("blk:start:notint"), service)
    assert result["ok"] is False
    assert "tidak valid" in fake_telegram.last("answer_callback_query")["text"]

    result = await handle_callback(callback_update("nonsense"), service)
    assert result["ok"] is False
    assert fake_telegram.last("answer_callback_query")["text"] == "Aksi tidak dikenal"


@pytest.mark.asyncio
async def test_day_lock_rollover_close_callbacks(
    service: TymService, fake_telegram: FakeTelegram
):
    service.db.update_daily_log(DATE, {"card_message_id": 500})
    planned = (await service.create_block(DATE, "Planned", "09:00", "10:00"))["block"]
    done = (await service.create_block(DATE, "Done", "10:00", "11:00"))["block"]
    await service.update_block_status(done["id"], "done")
    fake_telegram.calls.clear()

    # lock
    result = await handle_callback(callback_update(f"day:lock:{DATE}"), service)
    assert result["ok"] is True
    assert result["locked_count"] == 1
    assert service.db.get_block(planned["id"])["status"] == "locked"
    assert service.db.get_daily_log(DATE)["is_locked"] == 1
    media = fake_telegram.last("edit_message_media")
    assert media["message_id"] == 500
    assert "LOCKED" in media["caption"]
    assert _button_callbacks(media["reply_markup"]) == ["inbox:list"]
    assert "dikunci" in fake_telegram.last("answer_callback_query")["text"]

    # rollover
    result = await handle_callback(callback_update(f"day:rollover:{DATE}"), service)
    assert result["ok"] is True
    assert result["rolled_over_count"] == 1  # only planned/locked (now locked) rolled
    assert service.db.get_block(planned["id"])["status"] == "rolled_over"
    assert service.db.get_block(done["id"])["status"] == "done"
    assert fake_telegram.last("edit_message_media")["message_id"] == 500
    assert "rollover" in fake_telegram.last("answer_callback_query")["text"]

    # close
    result = await handle_callback(callback_update(f"day:close:{DATE}", message_id=888), service)
    assert result["ok"] is True
    assert service.db.get_daily_log(DATE)["evening_sent"] == 1
    assert "ditutup" in fake_telegram.last("answer_callback_query")["text"]
    markup_edit = fake_telegram.last("edit_message_reply_markup")
    assert markup_edit["message_id"] == 888
    assert markup_edit["reply_markup"] == {"inline_keyboard": []}

    # invalid date
    result = await handle_callback(callback_update("day:lock:not-a-date"), service)
    assert result["ok"] is False
    assert fake_telegram.last("answer_callback_query")["show_alert"] is True

    result = await handle_callback(callback_update("day:bogus:2026-12-16"), service)
    assert result["ok"] is False
    assert fake_telegram.last("answer_callback_query")["text"] == "Aksi hari tidak dikenal"


@pytest.mark.asyncio
async def test_inbox_list_and_weekend_callbacks(
    service: TymService, fake_telegram: FakeTelegram
):
    service.db.update_daily_log(DATE, {"card_message_id": 500})

    # Empty inbox: list + weekend
    result = await handle_callback(callback_update("inbox:list"), service)
    assert result["ok"] is True
    assert fake_telegram.last("answer_callback_query")["text"] == "📥 0 item"
    assert "Inbox kosong." in fake_telegram.last("send_message")["text"]

    result = await handle_callback(callback_update("inbox:weekend"), service)
    assert result["ok"] is True and result["scheduled_count"] == 0
    assert fake_telegram.last("answer_callback_query")["text"] == "📥 Inbox kosong."

    # With items
    await service.capture_inbox("Task_A selesai")
    await service.capture_inbox("Task B")
    fake_telegram.calls.clear()
    result = await handle_callback(callback_update("inbox:list"), service)
    assert result["ok"] is True
    assert fake_telegram.last("answer_callback_query")["text"] == "📥 2 item"
    message = fake_telegram.last("send_message")
    assert "Inbox Aktif* (2)" in message["text"]
    assert "1. [ID 1] Task\\_A selesai" in message["text"]
    assert "2. [ID 2] Task B" in message["text"]

    result = await handle_callback(callback_update("inbox:weekend"), service)
    assert result["ok"] is True
    assert result["scheduled_count"] == 2
    assert result["target_date"] == "2026-12-19"
    answer = fake_telegram.last("answer_callback_query")
    assert "2 item" in answer["text"] and "2026-12-19" in answer["text"]
    summary = fake_telegram.last("send_message")
    assert "Inbox ke Sabtu" in summary["text"]
    assert "09:00–09:30" in summary["text"]
    assert service.list_inbox()["count"] == 0
    assert fake_telegram.last("edit_message_media")["message_id"] == 500

    result = await handle_callback(callback_update("inbox:bogus"), service)
    assert result["ok"] is False
    assert fake_telegram.last("answer_callback_query")["text"] == "Aksi inbox tidak dikenal"


@pytest.mark.asyncio
async def test_slash_today_now_inbox_help(
    service: TymService, fake_telegram: FakeTelegram
):
    # /today sends a new photo and stores its message_id
    result = await handle_slash_command("/today", 12345, service)
    assert result["ok"] is True
    photo = fake_telegram.last("send_photo")
    assert result["message_id"] == photo["message_id"]
    assert service.db.get_daily_log(DATE)["card_message_id"] == photo["message_id"]
    assert _button_callbacks(photo["reply_markup"]) == ["inbox:list"]

    # /now with no blocks
    result = await handle_slash_command("/now", 12345, service)
    assert result["ok"] is True
    assert "Tidak ada blok aktif atau berikutnya" in result["text"]

    # /now next upcoming
    upcoming = (await service.create_block(DATE, "Fokus Siang", "11:00", "12:30"))["block"]
    text = build_now_message(service)
    assert "Berikutnya: *Fokus Siang* (11:00–12:30)" in text
    assert "Mulai dalam 60 menit." in text
    result = await handle_slash_command("/now", 12345, service)
    assert result["text"] == text

    # /now active block + remaining minutes
    await service.update_block_status(upcoming["id"], "active")
    set_now(service, datetime(2026, 12, 16, 11, 35, tzinfo=WIB))
    result = await handle_slash_command("/now@tym_bot", 12345, service)
    assert "Sedang" not in result["text"]  # /now uses ▶️ title format
    assert "▶️ *Fokus Siang* (11:00–12:30)" in result["text"]
    assert "Sisa ~55 menit." in result["text"]

    # active past its end
    set_now(service, datetime(2026, 12, 16, 13, 0, tzinfo=WIB))
    text = build_now_message(service)
    assert "Waktu blok sudah habis" in text

    # /inbox
    await service.capture_inbox("Ide tulisan")
    result = await handle_slash_command("/inbox", 12345, service)
    assert result["ok"] is True
    assert "Inbox Aktif* (1)" in result["text"]
    assert "1. [ID 1] Ide tulisan" in result["text"]
    await service.triage_inbox(1, "archive")
    result = await handle_slash_command("/inbox", 12345, service)
    assert "Inbox kosong." in result["text"]

    # /new clears AI history, /status reports runtime status
    service.db.add_chat_message("12345", "user", "halo")
    service.db.add_chat_message("12345", "assistant", "hai")
    result = await handle_slash_command("/new", 12345, service)
    assert result["ok"] is True
    assert result["cleared"] == 2
    assert "Sesi baru dimulai" in result["text"]
    assert service.db.get_chat_messages("12345") == []

    fake_ai = type("AI", (), {"configured": True, "model": "test-model", "handle_message": None})()
    result = await handle_slash_command("/status", 12345, service, ai=fake_ai)
    assert result["ok"] is True
    assert "Tym v" in result["text"]
    assert "AI: aktif (test-model)" in result["text"]
    assert "Telegram: polling" in result["text"]
    assert fake_telegram.last("send_message")["parse_mode"] is None

    # /help and unknown
    result = await handle_slash_command("/help", 12345, service)
    assert "/today" in result["text"] and "/now" in result["text"] and "/inbox" in result["text"]
    assert "/new" in result["text"] and "/status" in result["text"]
    result = await handle_slash_command("/whatever", 12345, service)
    assert "tidak dikenal" in result["text"]
    assert (await handle_slash_command("hello", 12345, service))["error"] == "not_a_command"


@pytest.mark.asyncio
async def test_process_update_routes_and_enforces_chat_id(
    service: TymService, fake_telegram: FakeTelegram
):
    result = await process_update(message_update("/inbox"), service)
    assert result["ok"] is True
    assert "Inbox kosong." in fake_telegram.last("send_message")["text"]

    calls_before = len(fake_telegram.calls)
    ignored = await process_update(message_update("/today", chat_id=999), service)
    assert ignored["ignored"] is True and ignored["reason"] == "chat_not_allowed"
    assert len(fake_telegram.calls) == calls_before

    ignored_cb = await process_update(callback_update("inbox:list", chat_id=999), service)
    assert ignored_cb["ignored"] is True
    assert len(fake_telegram.calls) == calls_before

    # Allowed callback goes through router
    result = await process_update(callback_update("inbox:list", chat_id=12345), service)
    assert result["ok"] is True
    assert len(fake_telegram.calls) > calls_before

    # Non-command message is ignored silently
    calls_before = len(fake_telegram.calls)
    plain = await process_update(message_update("halo"), service)
    assert plain["ignored"] is True
    assert len(fake_telegram.calls) == calls_before


def test_format_inbox_list_truncates_long_content():
    items = [{"id": i, "content": "x" * 500} for i in range(1, 20)]
    text = format_inbox_list(items)
    assert len(text) <= 3901
    assert "Inbox Aktif* (19)" in text
