"""Proactive engine tests: Morning Lock-in, T-10m nudges, Evening Shutdown."""

from __future__ import annotations

from datetime import datetime

import pytest
from conftest import WIB, FakeTelegram

from tym import scheduler
from tym.service import TymService

DATE = "2026-12-16"  # Wednesday
YESTERDAY = "2026-12-15"


def at(hour: int, minute: int = 0, second: int = 0) -> datetime:
    return datetime(2026, 12, 16, hour, minute, second, tzinfo=WIB)


@pytest.mark.asyncio
async def test_morning_lockin_generates_routine_blocks_and_sends_draft_card(
    service: TymService, fake_telegram: FakeTelegram
):
    # Rolled-over block from yesterday should be mentioned, planned one should not
    service.db.insert_block(
        block_date=YESTERDAY,
        title="Rollover Lama",
        category="work",
        start_time="14:00",
        end_time="15:00",
        planned_minutes=60,
        status="rolled_over",
    )
    service.db.insert_block(
        block_date=YESTERDAY,
        title="Kemarin Selesai",
        category="work",
        start_time="16:00",
        end_time="17:00",
        planned_minutes=60,
        status="planned",
    )

    result = await scheduler.run_morning_lockin(service, now=at(8, 0))
    assert result["ok"] is True
    assert result["date"] == DATE
    assert result["created_count"] == 3  # 2 work + 1 evening deep work (Wednesday)
    assert result["rolled_over_count"] == 1
    assert result["conflict_count"] == 0
    assert result["message_id"] is not None

    blocks = service.db.blocks_for_date(DATE)
    assert [(b["title"], b["start_time"], b["end_time"], b["category"], b["status"]) for b in blocks] == [
        ("Fokus Kerja (Blok 1)", "09:00", "12:00", "work", "planned"),
        ("Fokus Kerja (Blok 2)", "13:30", "17:00", "work", "planned"),
        ("Deep Work: Side Project", "20:00", "21:30", "deep_work", "planned"),
    ]

    sent = fake_telegram.last("send_photo")
    assert sent["photo"].startswith(b"\x89PNG")
    assert "Morning Lock-in — Rabu, 16 Des 2026" in sent["caption"]
    assert "3 blok draft" in sent["caption"]
    assert "Rollover belum dijadwalkan" in sent["caption"]
    assert "Rollover Lama" in sent["caption"]
    assert "Kemarin Selesai" not in sent["caption"]
    buttons = [
        btn["callback_data"]
        for row in sent["reply_markup"]["inline_keyboard"]
        for btn in row
    ]
    assert buttons == [f"day:lock:{DATE}", "inbox:list"]

    log = service.db.get_daily_log(DATE)
    assert log["morning_sent"] == 1
    assert log["card_message_id"] == result["message_id"]

    # Idempotent: second morning run is skipped
    again = await scheduler.run_morning_lockin(service, now=at(8, 1))
    assert again["skipped"] is True
    assert len(fake_telegram.calls_of("send_photo")) == 1
    assert len(service.db.blocks_for_date(DATE)) == 3


@pytest.mark.asyncio
async def test_morning_lockin_skips_conflicting_templates(service: TymService):
    existing = await service.create_block(DATE, "Rapat Pagi", "09:30", "10:30")
    assert existing["ok"] is True
    result = await scheduler.run_morning_lockin(service, now=at(8, 0))
    assert result["ok"] is True
    assert result["created_count"] == 2
    assert result["conflict_count"] == 1
    titles = [b["title"] for b in service.db.blocks_for_date(DATE)]
    assert "Rapat Pagi" in titles
    assert "Fokus Kerja (Blok 1)" not in titles


@pytest.mark.asyncio
async def test_pre_block_nudge_window_status_and_reset(service: TymService, fake_telegram: FakeTelegram):
    skipped = (await service.create_block(DATE, "Skipped", "10:00", "11:00"))["block"]
    await service.update_block_status(skipped["id"], "skipped")
    # Skipped no longer blocks the slot
    planned = (await service.create_block(DATE, "Fokus Kerja (Blok 1)_*", "10:00", "11:00"))["block"]

    # 601 seconds before start -> not yet
    assert await scheduler.run_pre_block_nudges(service, now=at(9, 49, 59)) == []
    assert fake_telegram.calls_of("send_message") == []

    # Exactly 600 seconds before start -> sent
    sent = await scheduler.run_pre_block_nudges(service, now=at(9, 50, 0))
    assert [item["block_id"] for item in sent] == [planned["id"]]
    messages = fake_telegram.calls_of("send_message")
    assert len(messages) == 1
    first = messages[0]
    assert first["text"] == (
        "⏰ 10 menit lagi (10:00–11:00):\n"
        "*Fokus Kerja (Blok 1)\\_\\**"
    )
    callbacks = [
        btn["callback_data"]
        for row in first["reply_markup"]["inline_keyboard"]
        for btn in row
    ]
    assert callbacks == [
        f"blk:start:{planned['id']}",
        f"blk:snooze15:{planned['id']}",
        f"blk:trim45:{planned['id']}",
        f"blk:skip:{planned['id']}",
    ]
    assert service.db.get_block(planned["id"])["notified_pre"] == 1
    assert service.db.get_block(skipped["id"])["notified_pre"] == 0

    # Already notified -> no duplicate
    assert await scheduler.run_pre_block_nudges(service, now=at(9, 51, 0)) == []

    # Locked blocks also nudge once notified_pre is reset
    await service.update_block_status(planned["id"], "locked")
    service.db.update_block(planned["id"], {"notified_pre": 0})
    locked_sent = await scheduler.run_pre_block_nudges(service, now=at(9, 51, 0))
    assert [item["block_id"] for item in locked_sent] == [planned["id"]]
    assert len(fake_telegram.calls_of("send_message")) == 2

    # Exact boundary at start (0 seconds -> no nudge) and past start -> no nudge
    service.db.update_block(planned["id"], {"notified_pre": 0})
    assert await scheduler.run_pre_block_nudges(service, now=at(10, 0, 0)) == []
    assert await scheduler.run_pre_block_nudges(service, now=at(10, 0, 1)) == []

    # Active/done/skipped blocks never nudge
    service.db.update_block(planned["id"], {"notified_pre": 0, "status": "active"})
    assert await scheduler.run_pre_block_nudges(service, now=at(9, 50, 0)) == []
    service.db.update_block(planned["id"], {"status": "done"})
    assert await scheduler.run_pre_block_nudges(service, now=at(9, 50, 0)) == []


@pytest.mark.asyncio
async def test_evening_shutdown_updates_card_with_summary_and_keyboard(
    service: TymService, fake_telegram: FakeTelegram
):
    await scheduler.run_morning_lockin(service, now=at(8, 0))
    blocks = service.db.blocks_for_date(DATE)
    by_title = {b["title"]: b for b in blocks}
    await service.update_block_status(by_title["Fokus Kerja (Blok 1)"]["id"], "done")
    await service.update_block_status(by_title["Fokus Kerja (Blok 2)"]["id"], "skipped")
    await service.capture_inbox("Task inbox satu")
    await service.capture_inbox("Task inbox dua")
    card_id = service.db.get_daily_log(DATE)["card_message_id"]
    media_before = len(fake_telegram.calls_of("edit_message_media"))

    result = await scheduler.run_evening_shutdown(service, now=at(21, 45))
    assert result["ok"] is True
    assert result["message_id"] == card_id
    assert result["incomplete_count"] == 1
    assert result["inbox_count"] == 2
    assert "Evening Shutdown — Rabu, 16 Des 2026" in result["caption"]
    assert "1/3 blok selesai" in result["caption"]
    assert "Deep Work: Side Project" in result["caption"]
    assert "Fokus Kerja (Blok 2)" not in result["caption"]  # skipped -> not incomplete
    assert "Task inbox satu" in result["caption"]
    assert "Task inbox dua" in result["caption"]

    assert len(fake_telegram.calls_of("edit_message_media")) == media_before + 1
    edit = fake_telegram.last("edit_message_media")
    assert edit["message_id"] == card_id
    assert edit["photo"].startswith(b"\x89PNG")
    callbacks = [
        btn["callback_data"]
        for row in edit["reply_markup"]["inline_keyboard"]
        for btn in row
    ]
    assert callbacks == [
        f"day:rollover:{DATE}",
        "inbox:weekend",
        f"day:close:{DATE}",
    ]
    log = service.db.get_daily_log(DATE)
    assert log["evening_sent"] == 1
    assert log["card_message_id"] == card_id

    # Idempotent
    again = await scheduler.run_evening_shutdown(service, now=at(21, 50))
    assert again["skipped"] is True
    assert len(fake_telegram.calls_of("edit_message_media")) == media_before + 1


@pytest.mark.asyncio
async def test_evening_shutdown_sends_photo_when_no_card_exists(
    service: TymService, fake_telegram: FakeTelegram
):
    result = await scheduler.run_evening_shutdown(service, now=at(21, 45))
    assert result["ok"] is True
    assert len(fake_telegram.calls_of("send_photo")) == 1
    sent = fake_telegram.last("send_photo")
    assert result["message_id"] == sent["message_id"]
    assert "Semua blok selesai!" in sent["caption"]
    assert "Inbox bersih." in sent["caption"]
    assert service.db.get_daily_log(DATE)["card_message_id"] == sent["message_id"]


@pytest.mark.asyncio
async def test_scheduler_tick_sequence(service: TymService, fake_telegram: FakeTelegram):
    # 07:59 -> nothing
    summary = await scheduler.scheduler_tick(service, now=at(7, 59))
    assert summary["morning"] is None
    assert summary["nudges"] == []
    assert summary["evening"] is None
    assert fake_telegram.calls == []

    # 08:00 -> morning lock-in only
    summary = await scheduler.scheduler_tick(service, now=at(8, 0))
    assert summary["morning"]["ok"] is True
    assert summary["nudges"] == []
    assert summary["evening"] is None
    photo = fake_telegram.last("send_photo")
    assert f"day:lock:{DATE}" in str(photo["reply_markup"])

    # 08:50 -> T-10m nudge for the 09:00 block only
    summary = await scheduler.scheduler_tick(service, now=at(8, 50))
    assert summary["morning"] is None
    assert len(summary["nudges"]) == 1
    nudge = fake_telegram.last("send_message")
    assert "10 menit lagi (09:00–12:00)" in nudge["text"]
    assert "Fokus Kerja (Blok 1)" in nudge["text"]

    # 21:45 -> evening shutdown (morning not repeated, no nudge)
    summary = await scheduler.scheduler_tick(service, now=at(21, 45))
    assert summary["morning"] is None
    assert summary["nudges"] == []
    assert summary["evening"]["ok"] is True
    assert "Evening Shutdown" in summary["evening"]["caption"]

    # later ticks do nothing
    summary = await scheduler.scheduler_tick(service, now=at(22, 0))
    assert summary["morning"] is None and summary["evening"] is None
    assert summary["nudges"] == []


@pytest.mark.asyncio
async def test_scheduler_tick_skips_when_telegram_unconfigured(
    settings, db
):
    fake = FakeTelegram(configured=False)
    service = TymService(db, settings, fake, clock=lambda: at(8, 0))
    summary = await scheduler.scheduler_tick(service, now=at(8, 0))
    assert summary["skipped"] == "telegram_not_configured"
    assert fake.calls == []


def test_create_scheduler_registers_minute_job(service: TymService):
    scheduler_instance = scheduler.create_scheduler(service)
    job = scheduler_instance.get_job("tym-minute-tick")
    assert job is not None
    assert job.max_instances == 1
    assert job.coalesce is True
    next_fire = job.trigger.get_next_fire_time(
        None, datetime(2026, 12, 16, 13, 5, 30, tzinfo=WIB)
    )
    assert next_fire == datetime(2026, 12, 16, 13, 6, 0, tzinfo=WIB)
