"""Unit tests for deterministic scheduling rules and service mutations."""

from __future__ import annotations

from datetime import datetime

import pytest
from conftest import WIB, set_now

from tym.scheduling import (
    calculate_free_windows,
    find_conflict,
    find_suggested_slots,
    format_time,
    intervals_overlap,
    parse_date,
    parse_time,
    shift_or_resize_interval,
    validate_interval,
)
from tym.service import TymService

DATE = "2026-12-16"


def block(
    block_id: int,
    start: str,
    end: str,
    status: str = "planned",
    title: str | None = None,
) -> dict:
    return {
        "id": block_id,
        "block_date": DATE,
        "title": title or f"Block {block_id}",
        "category": "work",
        "start_time": start,
        "end_time": end,
        "planned_minutes": parse_time(end) - parse_time(start),
        "actual_minutes": 0,
        "status": status,
        "notified_pre": 0,
    }


# --------------------------------------------------------------- pure rules
def test_time_parsing_and_validation():
    assert parse_time("07:00") == 420
    assert parse_time("23:00") == 1380
    assert format_time(540) == "09:00"
    assert format_time(1380) == "23:00"
    with pytest.raises(ValueError):
        parse_time("9:00")
    with pytest.raises(ValueError):
        parse_time("24:00")
    with pytest.raises(ValueError):
        parse_time("09:60")
    assert parse_date("2026-12-16").isoformat() == "2026-12-16"
    with pytest.raises(ValueError):
        parse_date("2026-02-30")
    with pytest.raises(ValueError):
        parse_date("16-12-2026")
    assert validate_interval("07:00", "23:00") == (420, 1380)
    with pytest.raises(ValueError):
        validate_interval("10:00", "10:00")
    with pytest.raises(ValueError):
        validate_interval("06:00", "08:00")
    with pytest.raises(ValueError):
        validate_interval("22:00", "23:30")


def test_overlap_condition_is_strict_half_open():
    assert intervals_overlap(540, 600, 570, 630) is True  # 09–10 vs 09:30–10:30
    assert intervals_overlap(540, 600, 599, 660) is True
    assert intervals_overlap(540, 600, 600, 660) is False  # adjacent is fine
    assert intervals_overlap(600, 660, 540, 600) is False
    assert intervals_overlap(540, 660, 570, 600) is True  # contained


def test_find_conflict_only_active_statuses_and_ignore_id():
    blocks = [
        block(1, "09:00", "10:00", "planned"),
        block(2, "11:00", "12:00", "skipped"),
        block(3, "13:00", "14:00", "rolled_over"),
        block(4, "15:00", "16:00", "done"),
        block(5, "17:00", "18:00", "active"),
        block(6, "19:00", "20:00", "locked"),
    ]
    assert find_conflict(parse_time("09:30"), parse_time("09:45"), blocks)["id"] == 1
    assert find_conflict(parse_time("11:00"), parse_time("12:00"), blocks) is None
    assert find_conflict(parse_time("13:00"), parse_time("14:00"), blocks) is None
    assert find_conflict(parse_time("15:30"), parse_time("16:30"), blocks)["id"] == 4
    assert find_conflict(parse_time("17:30"), parse_time("18:30"), blocks)["id"] == 5
    assert find_conflict(parse_time("19:30"), parse_time("20:30"), blocks)["id"] == 6
    assert (
        find_conflict(parse_time("09:30"), parse_time("09:45"), blocks, ignore_block_id=1)
        is None
    )


def test_free_windows_between_0700_and_2300():
    blocks = [
        block(1, "09:00", "10:00", "planned"),
        block(2, "11:00", "12:00", "skipped"),
        block(3, "13:00", "14:00", "done"),
        block(4, "14:00", "15:00", "rolled_over"),
        block(5, "16:00", "17:00", "locked"),
    ]
    windows = calculate_free_windows(blocks)
    assert windows == [
        {"start_time": "07:00", "end_time": "09:00", "duration_minutes": 120},
        {"start_time": "10:00", "end_time": "13:00", "duration_minutes": 180},
        {"start_time": "14:00", "end_time": "16:00", "duration_minutes": 120},
        {"start_time": "17:00", "end_time": "23:00", "duration_minutes": 360},
    ]
    assert calculate_free_windows([]) == [
        {"start_time": "07:00", "end_time": "23:00", "duration_minutes": 960}
    ]


def test_suggested_slots_are_nearest_free_equal_length():
    blocks = [
        block(1, "07:00", "08:00", "planned"),
        block(2, "09:00", "10:00", "planned"),
        block(3, "11:00", "12:00", "locked"),
        block(4, "13:00", "23:00", "planned"),
    ]
    # Free windows: 08:00–09:00 (60m), 10:00–11:00 (60m), 12:00–13:00 (60m)
    slots = find_suggested_slots(blocks, 60, parse_time("09:30"))
    assert len(slots) == 3
    assert {s["start_time"] for s in slots} == {"08:00", "10:00", "12:00"}
    for slot in slots:
        assert slot["duration_minutes"] == 60
        assert parse_time(slot["end_time"]) - parse_time(slot["start_time"]) == 60
    # Closest to 09:30 should come first (08:00 ends at 09:00, 10:00 starts 30m later)
    assert slots[0]["start_time"] == "10:00"


def test_suggested_slots_returns_up_to_three_and_empty_when_no_fit():
    blocks = [block(1, "07:00", "22:00", "planned")]
    # Only 22:00–23:00 free (60m); duration 120m cannot fit.
    assert find_suggested_slots(blocks, 120, 540) == []
    slots = find_suggested_slots(blocks, 60, 540)
    assert slots == [{"start_time": "22:00", "end_time": "23:00", "duration_minutes": 60}]
    # Large free day yields at most 3 suggestions
    many = find_suggested_slots([], 30, 540)
    assert len(many) == 3


def test_shift_and_trim_pure_rules():
    assert shift_or_resize_interval("09:00", "10:00", 15) == ("09:15", "10:15")
    assert shift_or_resize_interval("09:00", "10:00", -30) == ("08:30", "09:30")
    assert shift_or_resize_interval("09:00", "10:00", 0, 45) == ("09:00", "09:45")
    assert shift_or_resize_interval("09:15", "10:00", 15, 45) == ("09:30", "10:15")
    with pytest.raises(ValueError):
        shift_or_resize_interval("07:00", "08:00", -30)
    with pytest.raises(ValueError):
        shift_or_resize_interval("22:30", "23:00", 15)
    with pytest.raises(ValueError):
        shift_or_resize_interval("09:00", "10:00", 0, 0)


# ------------------------------------------------------------ service layer
@pytest.mark.asyncio
async def test_create_block_conflict_returns_suggestions_without_overwrite(service: TymService):
    first = await service.create_block(DATE, "Fokus", "09:00", "10:00", "work")
    assert first["ok"] is True
    assert first["block"]["planned_minutes"] == 60

    conflict = await service.create_block(DATE, "Bentrok", "09:30", "10:30", "deep_work")
    assert conflict["ok"] is False
    assert conflict["error"] == "conflict"
    assert conflict["conflicting_block"]["id"] == first["block"]["id"]
    assert conflict["conflicting_block"]["title"] == "Fokus"
    assert 1 <= len(conflict["suggested_slots"]) <= 3
    assert conflict["suggested_slots"][0] == {
        "start_time": "10:00",
        "end_time": "11:00",
        "duration_minutes": 60,
    }
    # Original block untouched, no second block inserted
    blocks = service.db.blocks_for_date(DATE)
    assert len(blocks) == 1
    assert blocks[0]["title"] == "Fokus"


@pytest.mark.asyncio
async def test_skipped_and_rolled_over_blocks_do_not_block_slots(service: TymService):
    created = await service.create_block(DATE, "A", "09:00", "10:00")
    block_id = created["block"]["id"]
    skipped = await service.update_block_status(block_id, "skipped")
    assert skipped["ok"] is True
    replacement = await service.create_block(DATE, "B", "09:00", "10:00", "personal")
    assert replacement["ok"] is True

    rolled = await service.create_block(DATE, "C", "11:00", "12:00")
    await service.update_block_status(rolled["block"]["id"], "rolled_over")
    after = await service.create_block(DATE, "D", "11:00", "12:00")
    assert after["ok"] is True


@pytest.mark.asyncio
async def test_adjacent_blocks_allowed_and_validation_errors(service: TymService):
    first = await service.create_block(DATE, "A", "09:00", "10:00")
    second = await service.create_block(DATE, "B", "10:00", "11:00")
    assert first["ok"] and second["ok"]
    # Status 'done' still blocks, 'active' still blocks
    await service.update_block_status(first["block"]["id"], "done")
    assert (await service.create_block(DATE, "C", "09:30", "09:45"))["error"] == "conflict"

    assert (await service.create_block(DATE, "X", "9:00", "10:00"))["error"] == "validation_error"
    assert (await service.create_block(DATE, "X", "10:00", "10:00"))["error"] == "validation_error"
    assert (await service.create_block(DATE, "X", "06:00", "07:00"))["error"] == "validation_error"
    assert (await service.create_block("2026-02-30", "X", "08:00", "09:00"))["error"] == "validation_error"
    assert (await service.create_block(DATE, "   ", "08:00", "09:00"))["error"] == "validation_error"
    assert (await service.create_block(DATE, "X", "08:00", "09:00", "unknown"))["error"] == "validation_error"


@pytest.mark.asyncio
async def test_shift_and_resize_with_conflict_and_notified_reset(service: TymService):
    set_now(service, datetime(2026, 12, 16, 8, 0, tzinfo=WIB))
    a = (await service.create_block(DATE, "A", "09:00", "10:00"))["block"]
    b = (await service.create_block(DATE, "B", "10:30", "11:30"))["block"]

    # Shifting A +45m would overlap B at 10:30–10:45
    conflict = await service.shift_or_resize_block(a["id"], offset_minutes=45)
    assert conflict["ok"] is False
    assert conflict["error"] == "conflict"
    assert conflict["conflicting_block"]["id"] == b["id"]
    assert 1 <= len(conflict["suggested_slots"]) <= 3
    assert {s["start_time"] for s in conflict["suggested_slots"]} == {
        "09:30",
        "11:30",
        "07:00",
    }

    # +15m is fine, and new start (09:15) is >10 min in future -> notified_pre reset
    service.db.update_block(a["id"], {"notified_pre": 1})
    shifted = await service.shift_or_resize_block(a["id"], offset_minutes=15)
    assert shifted["ok"] is True
    assert shifted["block"]["start_time"] == "09:15"
    assert shifted["block"]["end_time"] == "10:15"
    assert shifted["block"]["notified_pre"] == 0

    # Move A close to now (<10m away) with notified_pre=1 -> stays 1
    set_now(service, datetime(2026, 12, 16, 9, 10, tzinfo=WIB))
    service.db.update_block(a["id"], {"notified_pre": 1})
    shifted_back = await service.shift_or_resize_block(a["id"], offset_minutes=-15)
    assert shifted_back["ok"] is True
    assert shifted_back["block"]["start_time"] == "09:00"
    # 09:00 is in the past relative to 09:10, not future -> stays 1
    assert shifted_back["block"]["notified_pre"] == 1

    # Trim to 45m
    trimmed = await service.shift_or_resize_block(a["id"], new_duration_minutes=45)
    assert trimmed["ok"] is True
    assert trimmed["block"]["end_time"] == "09:45"
    assert trimmed["block"]["planned_minutes"] == 45

    # Resizing a very short block to 45m can create conflict with B if A starts late
    c = (await service.create_block(DATE, "C", "12:00", "12:10"))["block"]
    d = (await service.create_block(DATE, "D", "12:30", "13:00"))["block"]
    grow_conflict = await service.shift_or_resize_block(c["id"], new_duration_minutes=45)
    assert grow_conflict["ok"] is False
    assert grow_conflict["conflicting_block"]["id"] == d["id"]

    # Non-existent block / invalid inputs
    missing = await service.shift_or_resize_block(9999, offset_minutes=15)
    assert missing["error"] == "not_found"
    bad = await service.shift_or_resize_block(a["id"], offset_minutes=10000)
    assert bad["error"] == "validation_error"
    bad_duration = await service.shift_or_resize_block(a["id"], new_duration_minutes=0)
    assert bad_duration["error"] == "validation_error"


@pytest.mark.asyncio
async def test_update_block_status_rules(service: TymService):
    created = await service.create_block(DATE, "A", "09:00", "10:00")
    block_id = created["block"]["id"]
    done = await service.update_block_status(block_id, "done")
    assert done["ok"] is True
    assert done["block"]["status"] == "done"
    assert done["block"]["actual_minutes"] == 60  # defaults to planned_minutes

    explicit = await service.update_block_status(block_id, "done", actual_minutes=42)
    assert explicit["block"]["actual_minutes"] == 42

    active = await service.update_block_status(block_id, "active")
    assert active["block"]["status"] == "active"
    assert active["block"]["actual_minutes"] == 42  # untouched when not provided

    invalid = await service.update_block_status(block_id, "nope")
    assert invalid["ok"] is False and invalid["error"] == "validation_error"
    missing = await service.update_block_status(999, "done")
    assert missing["ok"] is False and missing["error"] == "not_found"
    negative = await service.update_block_status(block_id, "done", actual_minutes=-5)
    assert negative["ok"] is False and negative["error"] == "validation_error"


@pytest.mark.asyncio
async def test_get_agenda_stats_and_free_windows(service: TymService):
    await service.create_block(DATE, "A", "09:00", "10:00")
    b = (await service.create_block(DATE, "B", "11:00", "12:30", "deep_work"))["block"]
    c = (await service.create_block(DATE, "C", "13:00", "13:30", "personal"))["block"]
    await service.update_block_status(b["id"], "done", actual_minutes=80)
    await service.update_block_status(c["id"], "skipped")
    await service.capture_inbox("satu")

    agenda = service.get_agenda(DATE)
    assert agenda["ok"] is True
    assert agenda["date"] == DATE
    assert len(agenda["blocks"]) == 3
    assert agenda["stats"] == {
        "total_blocks": 3,
        "completed_blocks": 1,
        "planned_minutes": 60 + 90 + 30,
        "actual_minutes": 80,
    }
    assert agenda["unprocessed_inbox_count"] == 1
    # Skipped block at 13:00–13:30 does not split free time
    assert {"start_time": "12:30", "end_time": "23:00", "duration_minutes": 630} in agenda[
        "free_windows"
    ]
    # Empty date defaults to today (service clock: 2026-12-16)
    today = service.get_agenda("")
    assert today["date"] == DATE
    assert service.get_agenda("bad")["ok"] is False
