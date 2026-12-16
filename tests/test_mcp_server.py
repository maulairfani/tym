"""FastMCP tool schema + end-to-end tests for all 7 Tym tools."""

from __future__ import annotations

import json

import pytest
from conftest import FakeTelegram

from tym import mcp_server
from tym.service import TymService

DATE = "2026-12-16"
EXPECTED_TOOLS = {
    "get_agenda",
    "create_block",
    "shift_or_resize_block",
    "update_block_status",
    "capture_inbox",
    "list_inbox",
    "triage_inbox",
}


@pytest.mark.asyncio
async def test_mcp_exposes_exactly_seven_tools_with_schemas():
    tools = await mcp_server.mcp.list_tools()
    by_name = {tool.name: tool for tool in tools}
    assert set(by_name) == EXPECTED_TOOLS
    assert len(tools) == 7

    for tool in tools:
        assert tool.description
        assert tool.inputSchema["type"] == "object"

    agenda = by_name["get_agenda"].inputSchema
    assert agenda["properties"]["date"]["default"] == ""
    assert "required" not in agenda or agenda["required"] == []

    create = by_name["create_block"].inputSchema
    assert set(create["required"]) == {"date", "title", "start_time", "end_time"}
    assert create["properties"]["category"]["default"] == "work"

    shift = by_name["shift_or_resize_block"].inputSchema
    assert shift["required"] == ["block_id"]
    assert shift["properties"]["offset_minutes"]["default"] == 0
    assert "new_duration_minutes" in shift["properties"]

    status = by_name["update_block_status"].inputSchema
    assert set(status["required"]) == {"block_id", "status"}
    assert "actual_minutes" in status["properties"]

    capture = by_name["capture_inbox"].inputSchema
    assert capture["required"] == ["content"]

    inbox = by_name["list_inbox"].inputSchema
    assert inbox.get("properties", {}) == {}

    triage = by_name["triage_inbox"].inputSchema
    assert set(triage["required"]) == {"item_id", "action"}
    assert set(triage["properties"]) == {
        "item_id",
        "action",
        "target_date",
        "start_time",
        "end_time",
        "category",
    }
    assert triage["properties"]["category"]["default"] == "personal"


@pytest.mark.asyncio
async def test_mcp_tools_end_to_end(service: TymService, fake_telegram: FakeTelegram):
    mcp_server.set_service(service)
    try:
        # get_agenda default date -> today in service clock
        agenda = await mcp_server.get_agenda("")
        assert agenda["ok"] is True and agenda["date"] == DATE
        assert agenda["free_windows"] == [
            {"start_time": "07:00", "end_time": "23:00", "duration_minutes": 960}
        ]
        assert agenda["unprocessed_inbox_count"] == 0

        # create_block through the registered MCP tool (structured content)
        content, structured = await mcp_server.mcp.call_tool(
            "create_block",
            {
                "date": DATE,
                "title": "Deep Work",
                "start_time": "09:00",
                "end_time": "10:30",
                "category": "deep_work",
            },
        )
        assert json.loads(content[0].text)["block"]["id"] == structured["block"]["id"]
        assert structured["ok"] is True
        block_id = structured["block"]["id"]
        assert structured["block"]["planned_minutes"] == 90

        # conflict carries conflicting_block + <=3 suggested slots
        conflict = await mcp_server.create_block(DATE, "Bentrok", "10:00", "11:00")
        assert conflict["ok"] is False and conflict["error"] == "conflict"
        assert conflict["conflicting_block"]["id"] == block_id
        assert 1 <= len(conflict["suggested_slots"]) <= 3

        # shift + resize (trim to 45m)
        shifted = await mcp_server.shift_or_resize_block(block_id, offset_minutes=15)
        assert shifted["ok"] is True
        assert shifted["block"]["start_time"] == "09:15"
        assert shifted["block"]["end_time"] == "10:45"
        trimmed = await mcp_server.shift_or_resize_block(
            block_id, offset_minutes=0, new_duration_minutes=45
        )
        assert trimmed["ok"] is True
        assert trimmed["block"]["end_time"] == "10:00"
        assert trimmed["block"]["planned_minutes"] == 45

        # status done defaults actual_minutes to planned_minutes
        done = await mcp_server.update_block_status(block_id, "done")
        assert done["ok"] is True
        assert done["block"]["actual_minutes"] == 45
        assert done["block"]["status"] == "done"

        # inbox capture/list/triage
        captured = await mcp_server.capture_inbox("Riset kompetitor")
        assert captured["ok"] is True
        item_id = captured["item_id"]
        assert captured["unprocessed_count"] == 1
        listing = await mcp_server.list_inbox()
        assert [item["id"] for item in listing["items"]] == [item_id]
        assert listing["count"] == 1

        # schedule conflict leaves item unprocessed
        failed = await mcp_server.triage_inbox(
            item_id,
            "schedule",
            target_date=DATE,
            start_time="09:30",
            end_time="10:00",
        )
        assert failed["ok"] is False and failed["error"] == "conflict"
        assert (await mcp_server.list_inbox())["count"] == 1

        scheduled = await mcp_server.triage_inbox(
            item_id,
            "schedule",
            target_date=DATE,
            start_time="12:00",
            end_time="12:30",
        )
        assert scheduled["ok"] is True
        assert scheduled["status"] == "scheduled"
        assert scheduled["block"]["start_time"] == "12:00"
        assert (await mcp_server.list_inbox())["count"] == 0

        second = await mcp_server.capture_inbox("Arsipkan aku")
        archived = await mcp_server.triage_inbox(second["item_id"], "archive")
        assert archived["ok"] is True
        assert archived["status"] == "archived"

        final = await mcp_server.get_agenda(DATE)
        assert final["stats"]["total_blocks"] == 2
        assert final["stats"]["completed_blocks"] == 1
        assert final["stats"]["planned_minutes"] == 45 + 30
        assert final["stats"]["actual_minutes"] == 45
        assert final["unprocessed_inbox_count"] == 0
    finally:
        mcp_server.set_service(None)


@pytest.mark.asyncio
async def test_mcp_mutations_refresh_todays_card(service: TymService, fake_telegram: FakeTelegram):
    mcp_server.set_service(service)
    try:
        service.db.update_daily_log(DATE, {"card_message_id": 321})
        created = await mcp_server.create_block(DATE, "Live", "09:00", "10:00")
        assert created["ok"] is True
        media = fake_telegram.last("edit_message_media")
        assert media["message_id"] == 321
        await mcp_server.capture_inbox("Inbox live")
        assert "2 inbox" not in fake_telegram.last("edit_message_media")["caption"]
        assert "1 inbox" in fake_telegram.last("edit_message_media")["caption"]
    finally:
        mcp_server.set_service(None)


def test_build_service_initializes_schema_and_templates(settings, fake_telegram: FakeTelegram):
    service = mcp_server.build_service(settings)
    assert isinstance(service, TymService)
    assert settings.db_file().exists()
    # Seed templates exist for all days: 3 weekdays, 1 Saturday, 1 Sunday per day set
    assert len(service.db.routine_templates_for_day(0)) == 3  # Monday
    assert len(service.db.routine_templates_for_day(5)) == 1  # Saturday
    assert len(service.db.routine_templates_for_day(6)) == 1  # Sunday
    with service.db.connection() as conn:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    # Calling again does not duplicate seeds
    service2 = mcp_server.build_service(settings)
    with service2.db.connection() as conn:
        count = conn.execute("SELECT COUNT(*) FROM routine_templates").fetchone()[0]
    assert count == 5 * 3 + 1 + 1
