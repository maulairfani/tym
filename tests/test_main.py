"""FastAPI app tests: /health, webhook, polling loop, MCP HTTP endpoint."""

from __future__ import annotations

import asyncio
import json
from contextlib import suppress

import pytest
from conftest import FakeTelegram, message_update
from fastapi.testclient import TestClient

from tym import __version__
from tym.config import Settings
from tym.db import SCHEMA_VERSION
from tym.main import create_app, telegram_polling_loop
from tym.service import TymService


def make_app(service: TymService, **kwargs):
    defaults = dict(
        enable_mcp_http=False,
        enable_scheduler=False,
        enable_telegram=False,
    )
    defaults.update(kwargs)
    return create_app(service.settings, service=service, **defaults)


def test_health_endpoint(service: TymService):
    app = make_app(service)
    with TestClient(app) as client:
        response = client.get("/health")
        assert response.status_code == 200
        body = response.json()
        assert body["status"] == "ok"
        assert body["service"] == "tym"
        assert body["version"] == __version__
        assert body["schema_version"] == SCHEMA_VERSION
        assert body["date"] == "2026-12-16"
        assert body["time_wib"].startswith("2026-12-16T10:00:00")
        assert body["timezone"] == "Asia/Jakarta"
        assert body["telegram_mode"] == "polling"
        assert body["telegram_configured"] is True
        assert body["scheduler_running"] is False

        root = client.get("/").json()
        assert root["name"] == "tym"
        assert root["health"] == "/health"


def test_scheduler_starts_and_stops_with_lifespan(service: TymService):
    app = make_app(service, enable_scheduler=True)
    with TestClient(app) as client:
        body = client.get("/health").json()
        assert body["scheduler_running"] is True
    assert app.state.scheduler.running is False


def test_webhook_endpoint_processes_updates(service: TymService, fake_telegram: FakeTelegram):
    app = make_app(service)
    with TestClient(app) as client:
        response = client.post("/telegram/webhook", json=message_update("/inbox"))
        assert response.status_code == 200
        assert response.json() == {"ok": True}
        sent = fake_telegram.last("send_message")
        assert "Inbox kosong." in sent["text"]

        # Wrong chat ignored
        before = len(fake_telegram.calls)
        response = client.post(
            "/telegram/webhook", json=message_update("/inbox", chat_id=999)
        )
        assert response.status_code == 200
        assert len(fake_telegram.calls) == before

        bad = client.post(
            "/telegram/webhook",
            content=b"not-json",
            headers={"Content-Type": "application/json"},
        )
        assert bad.status_code == 400


def test_webhook_mode_registers_webhook_on_startup(db, fake_telegram: FakeTelegram, tmp_path):
    webhook_settings = Settings(
        _env_file=None,
        telegram_bot_token="test-token",
        telegram_chat_id="12345",
        telegram_mode="webhook",
        webhook_base_url="https://tym.example.com/",
        db_path=str(tmp_path / "webhook.db"),
        tz="Asia/Jakarta",
    )
    service = TymService(db, webhook_settings, fake_telegram)
    app = make_app(service, enable_telegram=True)
    with TestClient(app) as client:
        assert client.get("/health").json()["telegram_mode"] == "webhook"
        call = fake_telegram.last("set_webhook")
        assert call["url"] == "https://tym.example.com/telegram/webhook"
        assert fake_telegram.calls_of("get_updates") == []
        menu = fake_telegram.last("set_my_commands")
        commands = [item["command"] for item in menu["commands"]]
        assert commands == [
            "start",
            "today",
            "now",
            "inbox",
            "new",
            "status",
            "help",
        ]
        assert all(item["description"] for item in menu["commands"])


@pytest.mark.asyncio
async def test_polling_loop_processes_updates_and_tracks_offset(service: TymService):
    class PollFake(FakeTelegram):
        def __init__(self):
            super().__init__()
            self.offsets: list[int | None] = []
            self.second_call = asyncio.Event()

        async def get_updates(self, *, offset=None, timeout=25, allowed_updates=None):
            self.offsets.append(offset)
            if len(self.offsets) == 1:
                return [{"update_id": 41, **message_update("/inbox")}]
            self.second_call.set()
            await asyncio.sleep(30)
            return []

    fake = PollFake()
    service.telegram = fake  # type: ignore[assignment]
    task = asyncio.create_task(telegram_polling_loop(service))
    try:
        await asyncio.wait_for(fake.second_call.wait(), timeout=2)
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task
    assert fake.offsets[0] is None
    assert fake.offsets[1] == 42
    sent = fake.last("send_message")
    assert "Inbox kosong." in sent["text"]


def test_mcp_streamable_http_endpoint(service: TymService):
    app = make_app(service, enable_mcp_http=True)
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
        "Host": "127.0.0.1:8765",
    }
    initialize = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-03-26",
            "capabilities": {},
            "clientInfo": {"name": "pytest", "version": "0.1"},
        },
    }
    with TestClient(app) as client:
        response = client.post("/mcp", json=initialize, headers=headers)
        assert response.status_code == 200
        data_line = next(
            line[len("data: ") :]
            for line in response.text.splitlines()
            if line.startswith("data: ")
        )
        assert json.loads(data_line)["result"]["serverInfo"]["version"] == __version__
        session_id = response.headers.get("mcp-session-id")
        assert session_id
        headers["mcp-session-id"] = session_id
        response = client.post(
            "/mcp",
            json={"jsonrpc": "2.0", "method": "notifications/initialized"},
            headers=headers,
        )
        assert response.status_code == 202
        response = client.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
            headers=headers,
        )
        assert response.status_code == 200
        assert "get_agenda" in response.text
        assert "triage_inbox" in response.text
