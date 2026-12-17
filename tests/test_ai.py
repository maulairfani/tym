"""Built-in Timo AI chat tests using a mocked OpenAI-compatible endpoint."""

from __future__ import annotations

import json

import httpx
import pytest
from conftest import FakeTelegram, callback_update, message_update
from fastapi.testclient import TestClient

from tym.ai import TymAI
from tym.callbacks import handle_slash_command, process_update
from tym.main import create_app
from tym.service import TymService

DATE = "2026-12-16"
NEXT_DATE = "2026-12-17"


def completion(message: dict) -> dict:
    return {"choices": [{"message": message}]}


def tool_completion(name: str, arguments: dict | str, call_id: str = "call_1") -> dict:
    raw = arguments if isinstance(arguments, str) else json.dumps(arguments)
    return completion(
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {
                    "id": call_id,
                    "type": "function",
                    "function": {"name": name, "arguments": raw},
                }
            ],
        }
    )


def make_ai(service: TymService, settings, responses, **kwargs):
    requests: list[dict] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        await request.aread()
        body = json.loads(request.content)
        requests.append(
            {
                "url": str(request.url),
                "headers": dict(request.headers),
                "body": body,
            }
        )
        response = responses(len(requests), body)
        if isinstance(response, httpx.Response):
            return response
        return httpx.Response(200, json=response)

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    ai_settings = settings.model_copy(
        update={
            "llm_api_key": "test-key",
            "llm_base_url": "https://llm.example/v1",
            "llm_model": "opencode-go/test-model",
            "ai_history_limit": 4,
            "llm_timeout_seconds": 5.0,
        }
    )
    return TymAI(service, settings=ai_settings, http_client=http, **kwargs), requests, http


@pytest.mark.asyncio
async def test_ai_direct_reply_persists_history_and_sends_tools(service: TymService, settings):
    ai, requests, http = make_ai(
        service,
        settings,
        lambda n, body: completion(
            {"role": "assistant", "content": "Halo juga, Irfani."}
            if n == 1
            else {"role": "assistant", "content": "Masih siap."}
        ),
    )
    try:
        assert ai.configured is True
        assert ai.model == "test-model"
        result = await ai.handle_message("12345", "halo timo")
        assert result["ok"] is True
        assert result["reply"] == "Halo juga, Irfani."

        first = requests[0]
        assert first["url"] == "https://llm.example/v1/chat/completions"
        assert first["headers"]["authorization"] == "Bearer test-key"
        assert first["body"]["model"] == "test-model"
        assert first["body"]["tool_choice"] == "auto"
        tool_names = [t["function"]["name"] for t in first["body"]["tools"]]
        assert tool_names == [
            "get_agenda",
            "create_block",
            "shift_or_resize_block",
            "update_block_status",
            "capture_inbox",
            "list_inbox",
            "triage_inbox",
        ]
        messages = first["body"]["messages"]
        assert messages[0]["role"] == "system"
        assert "Timo" in messages[0]["content"]
        assert "Rabu, 16 Des 2026" in messages[0]["content"]
        assert messages[-1] == {"role": "user", "content": "halo timo"}

        stored = service.db.get_chat_messages("12345")
        assert [(m["role"], m["content"]) for m in stored] == [
            ("user", "halo timo"),
            ("assistant", "Halo juga, Irfani."),
        ]

        second = await ai.handle_message("12345", "kamu masih siap?")
        assert second["ok"] is True
        history_messages = requests[1]["body"]["messages"]
        assert [m["role"] for m in history_messages] == [
            "system",
            "user",
            "assistant",
            "user",
        ]
        assert history_messages[1]["content"] == "halo timo"
        assert history_messages[2]["content"] == "Halo juga, Irfani."
        assert len(service.db.get_chat_messages("12345")) == 4
    finally:
        await http.aclose()


@pytest.mark.asyncio
async def test_ai_history_is_limited(service: TymService, settings):
    ai, requests, http = make_ai(
        service,
        settings,
        lambda n, body: completion({"role": "assistant", "content": f"balasan {n}"}),
    )
    try:
        for i in range(3):
            await ai.handle_message("12345", f"pesan {i}")
        # ai_history_limit=4 -> before third user message there are 4 stored messages,
        # so the third request includes all 4 + new user message.
        third_messages = requests[2]["body"]["messages"]
        assert len(third_messages) == 1 + 4 + 1
        assert [m["role"] for m in third_messages[1:]] == [
            "user",
            "assistant",
            "user",
            "assistant",
            "user",
        ]
    finally:
        await http.aclose()


@pytest.mark.asyncio
async def test_ai_tool_call_executes_deterministic_create_block(service: TymService, settings):
    tool_payloads: list[dict] = []

    def responder(n: int, body: dict) -> dict:
        if n == 1:
            return tool_completion(
                "create_block",
                {
                    "date": NEXT_DATE,
                    "title": "Deep Work: Side Project",
                    "start_time": "09:00",
                    "end_time": "10:30",
                    "category": "deep_work",
                },
            )
        tool_payloads.append(json.loads(body["messages"][-1]["content"]))
        return completion(
            {
                "role": "assistant",
                "content": "Siap, Deep Work besok jam 09:00-10:30 sudah dijadwalkan.",
            }
        )

    ai, requests, http = make_ai(service, settings, responder)
    try:
        result = await ai.handle_message("12345", "Jadwalkan deep work besok 9-10.30")
        assert result["ok"] is True
        assert "Deep Work" in result["reply"]
        assert result["tool_calls"][0]["name"] == "create_block"
        assert result["tool_calls"][0]["ok"] is True

        created = service.db.blocks_for_date(NEXT_DATE)
        assert len(created) == 1
        assert created[0]["title"] == "Deep Work: Side Project"
        assert created[0]["category"] == "deep_work"
        assert created[0]["start_time"] == "09:00"
        assert created[0]["end_time"] == "10:30"

        assert tool_payloads[0]["ok"] is True
        assert tool_payloads[0]["block"]["id"] == created[0]["id"]
        second_messages = requests[1]["body"]["messages"]
        assert second_messages[-2]["role"] == "assistant"
        assert second_messages[-2]["tool_calls"][0]["id"] == "call_1"
        assert second_messages[-1]["role"] == "tool"
        assert second_messages[-1]["tool_call_id"] == "call_1"

        # Only user + final assistant are stored, not tool plumbing
        stored = service.db.get_chat_messages("12345")
        assert [m["role"] for m in stored] == ["user", "assistant"]
    finally:
        await http.aclose()


@pytest.mark.asyncio
async def test_ai_conflict_is_returned_to_model_without_overwrite(
    service: TymService, settings
):
    existing = (await service.create_block(DATE, "Fokus", "09:00", "10:00"))["block"]
    captured: list[dict] = []

    def responder(n: int, body: dict) -> dict:
        if n == 1:
            return tool_completion(
                "create_block",
                {
                    "date": DATE,
                    "title": "Bentrok",
                    "start_time": "09:30",
                    "end_time": "10:30",
                },
            )
        captured.append(json.loads(body["messages"][-1]["content"]))
        return completion(
            {
                "role": "assistant",
                "content": "Jam itu bentrok dengan Fokus. Pilih 10:00-11:00 atau 08:00-09:00?",
            }
        )

    ai, _, http = make_ai(service, settings, responder)
    try:
        result = await ai.handle_message("12345", "Bikin blok bentrok jam 9.30")
        assert result["ok"] is True
        assert "bentrok" in result["reply"].lower()
        assert captured[0]["ok"] is False
        assert captured[0]["error"] == "conflict"
        assert captured[0]["conflicting_block"]["id"] == existing["id"]
        assert 1 <= len(captured[0]["suggested_slots"]) <= 3
        assert len(service.db.blocks_for_date(DATE)) == 1
    finally:
        await http.aclose()


@pytest.mark.asyncio
async def test_ai_handles_malformed_tool_args_and_multiple_tool_calls(
    service: TymService, settings
):
    tool_results: list[dict] = []

    def responder(n: int, body: dict) -> dict:
        if n == 1:
            return completion(
                {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": "bad_1",
                            "type": "function",
                            "function": {"name": "create_block", "arguments": "{bad json"},
                        },
                        {
                            "id": "ok_2",
                            "type": "function",
                            "function": {
                                "name": "capture_inbox",
                                "arguments": json.dumps({"content": "Ide baru"}),
                            },
                        },
                    ],
                }
            )
        tool_results.extend(
            json.loads(m["content"])
            for m in body["messages"]
            if m["role"] == "tool"
        )
        return completion({"role": "assistant", "content": "Sudah aku catat di inbox."})

    ai, requests, http = make_ai(service, settings, responder)
    try:
        result = await ai.handle_message("12345", "catat ide baru")
        assert result["ok"] is True
        assert len(result["tool_calls"]) == 2
        assert result["tool_calls"][0]["ok"] is False
        assert result["tool_calls"][1]["ok"] is True
        assert tool_results[0]["error"] == "validation_error"
        assert tool_results[1]["unprocessed_count"] == 1
        assert service.list_inbox()["count"] == 1
        tool_messages = [m for m in requests[1]["body"]["messages"] if m["role"] == "tool"]
        assert [m["tool_call_id"] for m in tool_messages] == ["bad_1", "ok_2"]
    finally:
        await http.aclose()


@pytest.mark.asyncio
async def test_ai_api_error_returns_error_and_process_update_sends_fallback(
    service: TymService, settings, fake_telegram: FakeTelegram
):
    def responder(n: int, body: dict) -> httpx.Response:
        return httpx.Response(
            500, json={"error": {"message": "upstream boom"}}
        )

    ai, _, http = make_ai(service, settings, responder)
    try:
        result = await ai.handle_message("12345", "halo")
        assert result["ok"] is False
        assert result["error"] == "ai_error"
        assert "500" in result["message"]
        assert "test-key" not in result["message"]
        # User message persisted, no assistant reply persisted
        stored = service.db.get_chat_messages("12345")
        assert [m["role"] for m in stored] == ["user"]

        update_result = await process_update(
            message_update("halo timo"), service, ai=ai
        )
        assert update_result["ok"] is False
        sent = fake_telegram.last("send_message")
        assert "nggak bisa dihubungi" in sent["text"]
        assert sent["parse_mode"] is None
        assert update_result["sent"] is True
    finally:
        await http.aclose()


@pytest.mark.asyncio
async def test_ai_max_tool_iterations_fallback(service: TymService, settings):
    ai, requests, http = make_ai(
        service,
        settings,
        lambda n, body: tool_completion("list_inbox", {}, call_id=f"call_{n}"),
        max_tool_iterations=2,
    )
    try:
        result = await ai.handle_message("12345", "loop terus")
        assert result["ok"] is True
        assert result["truncated"] is True
        assert "belum selesai" in result["reply"]
        assert len(requests) == 2
        assert len(service.db.get_chat_messages("12345")) == 2
    finally:
        await http.aclose()


@pytest.mark.asyncio
async def test_ai_not_configured(service: TymService, settings):
    unconfigured = settings.model_copy(update={"llm_api_key": ""})
    ai = TymAI(service, settings=unconfigured)
    assert ai.configured is False
    result = await ai.handle_message("12345", "halo")
    assert result["ok"] is False
    assert result["error"] == "ai_not_configured"
    assert service.db.get_chat_messages("12345") == []


class FakeAI:
    configured = True

    def __init__(self, result: dict):
        self.result = result
        self.calls: list[tuple[str, str]] = []

    async def handle_message(self, chat_id, text):
        self.calls.append((str(chat_id), text))
        return self.result


@pytest.mark.asyncio
async def test_process_update_routes_free_text_to_ai_with_plain_parse_mode(
    service: TymService, fake_telegram: FakeTelegram
):
    fake_ai = FakeAI({"ok": True, "reply": "Halo dari Timo.", "tool_calls": []})
    result = await process_update(message_update("halo timo"), service, ai=fake_ai)
    assert result["ok"] is True
    assert result["sent"] is True
    assert fake_ai.calls == [("12345", "halo timo")]
    sent = fake_telegram.last("send_message")
    assert sent["text"] == "Halo dari Timo."
    assert sent["parse_mode"] is None
    assert sent["chat_id"] == 12345

    # Wrong chat is rejected before reaching AI
    before = len(fake_ai.calls)
    ignored = await process_update(
        message_update("halo timo", chat_id=999), service, ai=fake_ai
    )
    assert ignored["ignored"] is True
    assert len(fake_ai.calls) == before

    # AI not configured -> ignored, no message sent
    before_calls = len(fake_telegram.calls)
    ignored = await process_update(
        message_update("halo timo"),
        service,
        ai=type("OffAI", (), {"configured": False})(),
    )
    assert ignored["ignored"] is True
    assert ignored["reason"] == "ai_not_configured"
    assert len(fake_telegram.calls) == before_calls

    # AI raising an exception is handled defensively and still replies
    class BoomAI:
        configured = True

        async def handle_message(self, chat_id, text):
            raise RuntimeError("boom")

    result = await process_update(message_update("halo timo"), service, ai=BoomAI())
    assert result["ok"] is False
    assert "nggak bisa dihubungi" in fake_telegram.last("send_message")["text"]


@pytest.mark.asyncio
async def test_reset_slash_clears_ai_history(service: TymService, fake_telegram: FakeTelegram):
    service.db.add_chat_message("12345", "user", "halo")
    service.db.add_chat_message("12345", "assistant", "hai")
    result = await handle_slash_command("/reset", 12345, service)
    assert result["ok"] is True
    assert result["cleared"] == 2
    assert "2 pesan" in result["text"]
    assert service.db.get_chat_messages("12345") == []
    assert fake_telegram.last("send_message")["parse_mode"] is None

    # /clear alias and empty history
    result = await handle_slash_command("/clear", 12345, service)
    assert result["ok"] is True
    assert result["cleared"] == 0


def test_health_reports_ai_configured(service: TymService):
    app = create_app(
        service.settings,
        service=service,
        ai=FakeAI({"ok": True, "reply": "x"}),
        enable_mcp_http=False,
        enable_scheduler=False,
        enable_telegram=False,
    )
    with TestClient(app) as client:
        health = client.get("/health").json()
        assert health["ai_configured"] is True
    with TestClient(app) as client:
        # No AI injected -> falls back to TymAI built from settings (no key in tests)
        app2 = create_app(
            service.settings,
            service=service,
            enable_mcp_http=False,
            enable_scheduler=False,
            enable_telegram=False,
        )
        with TestClient(app2) as client2:
            assert client2.get("/health").json()["ai_configured"] is False


def test_chat_messages_db_helpers(service: TymService):
    for i in range(5):
        service.db.add_chat_message("42", "user" if i % 2 == 0 else "assistant", f"m{i}")
    service.db.add_chat_message("99", "user", "other")
    recent = service.db.get_chat_messages("42", limit=3)
    assert [m["content"] for m in recent] == ["m2", "m3", "m4"]
    assert [m["id"] for m in recent] == sorted(m["id"] for m in recent)
    assert service.db.clear_chat_history("42") == 5
    assert service.db.get_chat_messages("42") == []
    assert len(service.db.get_chat_messages("99")) == 1


def test_callback_update_unaffected_by_ai(service: TymService, fake_telegram: FakeTelegram):
    # ensure callback path still works unchanged when ai is present
    import asyncio

    fake_ai = FakeAI({"ok": True, "reply": "tidak dipakai"})
    result = asyncio.run(process_update(callback_update("inbox:list"), service, ai=fake_ai))
    assert result["ok"] is True
    assert fake_ai.calls == []
