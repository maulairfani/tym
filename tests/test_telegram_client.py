"""TelegramClient request-encoding tests using httpx.MockTransport."""

from __future__ import annotations

import json
from urllib.parse import parse_qs

import httpx
import pytest

from tym.telegram_client import (
    TelegramClient,
    TelegramError,
    button,
    empty_keyboard,
    escape_markdown,
    inline_keyboard,
)


async def test_configured_requires_token_and_chat_id():
    assert TelegramClient("tok", "123").configured is True
    assert TelegramClient("tok", "").configured is False
    assert TelegramClient("", "123").configured is False


@pytest.mark.asyncio
async def test_send_message_encodes_form_and_reply_markup():
    captured: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        await request.aread()
        captured.append(request)
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 77}})

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    client = TelegramClient("TOKEN", "12345", http_client=http)
    result = await client.send_message(
        "Halo *dunia*",
        reply_markup=inline_keyboard([[("▶️ Mulai", "blk:start:1")]]),
    )
    assert result == {"message_id": 77}
    request = captured[0]
    assert str(request.url) == "https://api.telegram.org/botTOKEN/sendMessage"
    form = parse_qs(request.content.decode())
    assert form["chat_id"] == ["12345"]
    assert form["text"] == ["Halo *dunia*"]
    assert form["parse_mode"] == ["Markdown"]
    assert form["disable_web_page_preview"] == ["true"]
    assert json.loads(form["reply_markup"][0]) == {
        "inline_keyboard": [
            [{"text": "▶️ Mulai", "callback_data": "blk:start:1"}]
        ]
    }
    await http.aclose()


@pytest.mark.asyncio
async def test_photo_methods_send_multipart_and_edit_media_attach():
    captured: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        await request.aread()
        captured.append(request)
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 88}})

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    client = TelegramClient("TOKEN", "12345", http_client=http)
    png = b"\x89PNG\r\n\x1a\nfakepng"

    await client.send_photo(png, caption="*Card*", reply_markup=empty_keyboard())
    request = captured[0]
    assert request.url.path.endswith("/sendPhoto")
    assert request.headers["content-type"].startswith("multipart/form-data;")
    body = request.content
    assert b'name="photo"; filename="tym-card.png"' in body
    assert png in body
    assert b'name="caption"' in body and b"*Card*" in body
    assert b'name="reply_markup"' in body and b'"inline_keyboard":[]' in body

    await client.edit_message_media(88, png, caption="Updated", reply_markup=None)
    request = captured[1]
    assert request.url.path.endswith("/editMessageMedia")
    body = request.content
    assert b'name="message_id"' in body and b"88" in body
    assert b"attach://photo" in body
    assert b'"type":"photo"' in body
    assert png in body
    assert b'name="caption"' in body and b"Updated" in body
    await http.aclose()


@pytest.mark.asyncio
async def test_edit_text_edit_markup_answer_callback_and_updates():
    captured: list[tuple[str, dict, str]] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        await request.aread()
        method = request.url.path.rsplit("/", 1)[-1]
        form = parse_qs(request.content.decode())
        captured.append((method, form, request.headers.get("content-type", "")))
        if method == "getUpdates":
            return httpx.Response(200, json={"ok": True, "result": [{"update_id": 1}]})
        if method in (
            "setWebhook",
            "deleteWebhook",
            "answerCallbackQuery",
            "setMyCommands",
        ):
            return httpx.Response(200, json={"ok": True, "result": True})
        if method == "getMyCommands":
            return httpx.Response(
                200,
                json={"ok": True, "result": [{"command": "today", "description": "x"}]},
            )
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 5}})

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    client = TelegramClient("TOKEN", "12345", http_client=http)

    await client.edit_message_text(5, "new text")
    method, form, _ = captured[-1]
    assert method == "editMessageText"
    assert form["message_id"] == ["5"] and form["text"] == ["new text"]
    assert "reply_markup" not in form  # keep existing keyboard untouched

    await client.edit_message_reply_markup(5)
    method, form, _ = captured[-1]
    assert method == "editMessageReplyMarkup"
    assert json.loads(form["reply_markup"][0]) == {"inline_keyboard": []}

    assert await client.answer_callback_query("cq1", text="OK", show_alert=True) is True
    method, form, _ = captured[-1]
    assert method == "answerCallbackQuery"
    assert form["callback_query_id"] == ["cq1"]
    assert form["show_alert"] == ["true"]

    updates = await client.get_updates(offset=12, timeout=1)
    assert updates == [{"update_id": 1}]
    method, form, _ = captured[-1]
    assert method == "getUpdates"
    assert form["offset"] == ["12"] and form["timeout"] == ["1"]

    assert await client.set_webhook("https://example.com/telegram/webhook") is True
    method, form, _ = captured[-1]
    assert method == "setWebhook"
    assert form["url"] == ["https://example.com/telegram/webhook"]
    assert await client.delete_webhook() is True
    await http.aclose()


@pytest.mark.asyncio
async def test_set_and_get_my_commands_encoding():
    captured: list[tuple[str, dict]] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        await request.aread()
        method = request.url.path.rsplit("/", 1)[-1]
        captured.append((method, parse_qs(request.content.decode())))
        if method == "getMyCommands":
            return httpx.Response(
                200,
                json={"ok": True, "result": [{"command": "today", "description": "x"}]},
            )
        return httpx.Response(200, json={"ok": True, "result": True})

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    client = TelegramClient("TOKEN", "12345", http_client=http)
    ok = await client.set_my_commands(
        [
            ("/today", "Kartu timeline hari ini"),
            {"command": "new", "description": "Mulai percakapan baru"},
        ]
    )
    assert ok is True
    method, form = captured[-1]
    assert method == "setMyCommands"
    assert json.loads(form["commands"][0]) == [
        {"command": "today", "description": "Kartu timeline hari ini"},
        {"command": "new", "description": "Mulai percakapan baru"},
    ]
    commands = await client.get_my_commands()
    assert commands == [{"command": "today", "description": "x"}]
    assert captured[-1][0] == "getMyCommands"
    await http.aclose()


@pytest.mark.asyncio
async def test_errors_raise_telegram_error():
    async def handler(request: httpx.Request) -> httpx.Response:
        await request.aread()
        if request.url.path.endswith("/network"):
            raise httpx.ConnectError("boom", request=request)
        return httpx.Response(
            400,
            json={
                "ok": False,
                "error_code": 400,
                "description": "Bad Request: message to edit not found",
            },
        )

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    client = TelegramClient("TOKEN", "12345", http_client=http)
    with pytest.raises(TelegramError) as exc_info:
        await client.send_message("hi")
    assert exc_info.value.error_code == 400
    assert "message to edit not found" in exc_info.value.description
    assert "sendMessage" in str(exc_info.value)

    # Missing token raises before hitting network
    no_token = TelegramClient("", "12345")
    with pytest.raises(TelegramError):
        await no_token.send_message("hi")
    # Missing chat id raises
    with pytest.raises(TelegramError):
        await TelegramClient("TOKEN", "").send_message("hi")
    await http.aclose()


@pytest.mark.asyncio
async def test_network_error_becomes_telegram_error():
    async def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    client = TelegramClient("TOKEN", "12345", http_client=http)
    with pytest.raises(TelegramError) as exc_info:
        await client.send_message("hi")
    assert "network error" in exc_info.value.description
    await http.aclose()


def test_httpx_request_loggers_are_warning_or_higher():
    import logging

    from tym import telegram_client  # noqa: F401

    for name in ("httpx", "httpcore"):
        assert logging.getLogger(name).level >= logging.WARNING


def test_keyboard_helpers_and_markdown_escape():
    keyboard = inline_keyboard(
        [
            [("A", "a:1"), ("B", "b:2")],
            [button("C", "c:3")],
        ]
    )
    assert keyboard == {
        "inline_keyboard": [
            [
                {"text": "A", "callback_data": "a:1"},
                {"text": "B", "callback_data": "b:2"},
            ],
            [{"text": "C", "callback_data": "c:3"}],
        ]
    }
    assert empty_keyboard() == {"inline_keyboard": []}
    assert escape_markdown("Fokus_Kerja *1* [x] `y` \\") == (
        "Fokus\\_Kerja \\*1\\* \\[x\\] \\`y\\` \\\\"
    )
