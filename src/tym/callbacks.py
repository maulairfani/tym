"""Inline button callback router and direct slash commands (zero LLM hops)."""

from __future__ import annotations

import logging
import math
from typing import Any

from . import __version__
from .renderer import format_indonesian_date
from .scheduling import parse_time
from .service import TymService
from .telegram_client import (
    TelegramError,
    empty_keyboard,
    escape_markdown,
    inline_keyboard,
)

logger = logging.getLogger(__name__)

INBOX_KEYBOARD = inline_keyboard([[("📥 Cek Inbox", "inbox:list")]])

# Telegram slash-command menu (registered via setMyCommands on startup).
BOT_COMMANDS: list[dict[str, str]] = [
    {"command": "start", "description": "Mulai Timo & lihat bantuan"},
    {"command": "today", "description": "Kartu timeline hari ini"},
    {"command": "now", "description": "Blok aktif atau berikutnya"},
    {"command": "inbox", "description": "Daftar inbox aktif"},
    {"command": "new", "description": "Mulai percakapan baru (hapus riwayat AI)"},
    {"command": "status", "description": "Status Tym & Timo"},
    {"command": "help", "description": "Cara pakai Timo"},
]


def _nudge_keyboard(block_id: int) -> dict:
    return inline_keyboard(
        [
            [
                ("▶️ Gas Mulai", f"blk:start:{block_id}"),
                ("⏩ +15m", f"blk:snooze15:{block_id}"),
            ],
            [
                ("✂️ Jadi 45m", f"blk:trim45:{block_id}"),
                ("⏭️ Skip", f"blk:skip:{block_id}"),
            ],
        ]
    )


def format_inbox_list(items: list[dict[str, Any]], heading: str = "📥 *Inbox Aktif*") -> str:
    """Format unprocessed inbox items with numbered IDs."""
    if not items:
        return f"{heading}\nInbox kosong."
    lines = [f"{heading} ({len(items)})"]
    for index, item in enumerate(items, start=1):
        content = str(item.get("content", "")).replace("\n", " ").strip()
        lines.append(f"{index}. [ID {item['id']}] {escape_markdown(content)}")
    text = "\n".join(lines)
    if len(text) > 3900:
        text = text[:3899].rstrip() + "…"
    return text


def build_now_message(service: TymService) -> str:
    """Compose the /now reply: active block + remaining time, or next block."""
    now = service.now()
    day = now.date().isoformat()
    blocks = service.db.blocks_for_date(day)
    now_minutes = now.hour * 60 + now.minute + now.second / 60

    active = sorted(
        (b for b in blocks if b["status"] == "active"),
        key=lambda b: (b["start_time"], b["id"]),
    )
    if active:
        block = active[0]
        end_min = parse_time(block["end_time"])
        remaining = end_min - now_minutes
        title = escape_markdown(block["title"])
        if remaining > 0:
            remaining_text = f"Sisa ~{math.ceil(remaining)} menit."
        else:
            remaining_text = "Waktu blok sudah habis — tandai selesai atau geser."
        return (
            f"▶️ *{title}* ({block['start_time']}–{block['end_time']})\n"
            f"{remaining_text}"
        )

    upcoming = sorted(
        (
            b
            for b in blocks
            if b["status"] in ("planned", "locked")
            and parse_time(b["start_time"]) >= now_minutes - 1e-9
        ),
        key=lambda b: (b["start_time"], b["id"]),
    )
    if upcoming:
        block = upcoming[0]
        start_min = parse_time(block["start_time"])
        wait = max(0, math.ceil(start_min - now_minutes))
        title = escape_markdown(block["title"])
        if wait <= 0:
            wait_text = "Dimulai sekarang."
        else:
            wait_text = f"Mulai dalam {wait} menit."
        return (
            f"⏭️ Berikutnya: *{title}* ({block['start_time']}–{block['end_time']})\n"
            f"{wait_text}"
        )

    return "Tidak ada blok aktif atau berikutnya hari ini."


async def _answer(
    service: TymService,
    callback_id: str,
    text: str | None = None,
    *,
    show_alert: bool = False,
) -> None:
    if not callback_id or not service.telegram.configured:
        return
    try:
        await service.telegram.answer_callback_query(
            callback_id, text=text, show_alert=show_alert
        )
    except TelegramError as exc:
        logger.warning("answerCallbackQuery failed: %s", exc)


async def _edit_text(
    service: TymService,
    chat_id: Any,
    message_id: int | None,
    text: str,
    reply_markup: dict | None = None,
) -> None:
    if message_id is None or not service.telegram.configured:
        return
    try:
        await service.telegram.edit_message_text(
            int(message_id),
            text,
            chat_id=chat_id or service.settings.telegram_chat_id,
            reply_markup=reply_markup,
        )
    except TelegramError as exc:
        logger.warning("editMessageText failed: %s", exc)


async def _send_message(
    service: TymService, chat_id: Any, text: str, *, parse_mode: str | None = "Markdown"
) -> dict[str, Any]:
    if not service.telegram.configured:
        return {
            "ok": False,
            "error": "telegram_not_configured",
            "message": "TELEGRAM_BOT_TOKEN is not set",
        }
    try:
        await service.telegram.send_message(
            text,
            chat_id=chat_id or service.settings.telegram_chat_id,
            parse_mode=parse_mode,
        )
    except TelegramError as exc:
        logger.warning("sendMessage failed: %s", exc)
        return {"ok": False, "error": "telegram_error", "message": str(exc), "text": text}
    return {"ok": True, "text": text}


def _failure_alert(prefix: str, result: dict[str, Any]) -> str:
    if result.get("error") == "conflict":
        conflict = result.get("conflicting_block") or {}
        return (
            f"{prefix}: bentrok dengan '{conflict.get('title', '?')}' "
            f"({conflict.get('start_time', '?')}–{conflict.get('end_time', '?')})"
        )
    return f"{prefix}: {result.get('message') or result.get('error') or 'gagal'}"


async def _handle_block_callback(
    service: TymService,
    action: str,
    block_id: int,
    callback_id: str,
    chat_id: Any,
    message_id: int | None,
) -> dict[str, Any]:
    if action == "start":
        result = await service.update_block_status(block_id, "active")
        if not result.get("ok"):
            await _answer(
                service, callback_id, _failure_alert("Gagal mulai", result), show_alert=True
            )
            return result
        block = result["block"]
        text = (
            f"▶️ Sedang berjalan: *{escape_markdown(block['title'])}* "
            f"({block['start_time']}–{block['end_time']})"
        )
        await _answer(service, callback_id, "▶️ Blok dimulai")
        await _edit_text(
            service,
            chat_id,
            message_id,
            text,
            inline_keyboard([[("✅ Selesai", f"blk:done:{block_id}")]]),
        )
        return {"ok": True, "callback": f"blk:start:{block_id}", "block": block}

    if action == "done":
        result = await service.update_block_status(block_id, "done")
        if not result.get("ok"):
            await _answer(
                service, callback_id, _failure_alert("Gagal selesai", result), show_alert=True
            )
            return result
        block = result["block"]
        text = f"✅ Selesai: *{escape_markdown(block['title'])}*"
        await _answer(service, callback_id, "✅ Selesai!")
        await _edit_text(service, chat_id, message_id, text, empty_keyboard())
        return {"ok": True, "callback": f"blk:done:{block_id}", "block": block}

    if action == "snooze15":
        result = await service.shift_or_resize_block(block_id, offset_minutes=15)
        if not result.get("ok"):
            await _answer(
                service,
                callback_id,
                _failure_alert("Tidak bisa snooze", result),
                show_alert=True,
            )
            return result
        block = result["block"]
        text = (
            f"⏰ Digeser +15m → {block['start_time']}–{block['end_time']}:\n"
            f"*{escape_markdown(block['title'])}*"
        )
        await _answer(service, callback_id, "⏩ Digeser +15 menit")
        await _edit_text(
            service, chat_id, message_id, text, _nudge_keyboard(block_id)
        )
        return {"ok": True, "callback": f"blk:snooze15:{block_id}", "block": block}

    if action == "trim45":
        result = await service.shift_or_resize_block(
            block_id, offset_minutes=0, new_duration_minutes=45
        )
        if not result.get("ok"):
            await _answer(
                service,
                callback_id,
                _failure_alert("Tidak bisa dipotong", result),
                show_alert=True,
            )
            return result
        block = result["block"]
        text = (
            f"✂️ Dipotong jadi 45m ({block['start_time']}–{block['end_time']}):\n"
            f"*{escape_markdown(block['title'])}*"
        )
        await _answer(service, callback_id, "✂️ Jadi 45 menit")
        await _edit_text(
            service, chat_id, message_id, text, _nudge_keyboard(block_id)
        )
        return {"ok": True, "callback": f"blk:trim45:{block_id}", "block": block}

    if action == "skip":
        result = await service.update_block_status(block_id, "skipped")
        if not result.get("ok"):
            await _answer(
                service, callback_id, _failure_alert("Gagal skip", result), show_alert=True
            )
            return result
        block = result["block"]
        text = f"⏭️ Di-skip: *{escape_markdown(block['title'])}*"
        await _answer(service, callback_id, "⏭️ Di-skip")
        await _edit_text(service, chat_id, message_id, text, empty_keyboard())
        return {"ok": True, "callback": f"blk:skip:{block_id}", "block": block}

    await _answer(service, callback_id, "Aksi blok tidak dikenal")
    return {"ok": False, "error": "unknown_callback", "callback": action}


async def _handle_day_callback(
    service: TymService,
    action: str,
    day: str,
    callback_id: str,
    chat_id: Any,
    message_id: int | None,
) -> dict[str, Any]:
    if action == "lock":
        result = await service.lock_day(day, reply_markup=INBOX_KEYBOARD)
        if not result.get("ok"):
            await _answer(
                service, callback_id, _failure_alert("Gagal kunci", result), show_alert=True
            )
            return result
        await _answer(
            service,
            callback_id,
            f"🔒 Jadwal dikunci ({result['locked_count']} blok)",
        )
        return {
            "ok": True,
            "callback": f"day:lock:{day}",
            "locked_count": result["locked_count"],
        }

    if action == "rollover":
        result = await service.rollover_day(day)
        if not result.get("ok"):
            await _answer(
                service,
                callback_id,
                _failure_alert("Gagal rollover", result),
                show_alert=True,
            )
            return result
        await _answer(
            service,
            callback_id,
            f"➡️ {result['rolled_over_count']} blok di-rollover",
        )
        return {
            "ok": True,
            "callback": f"day:rollover:{day}",
            "rolled_over_count": result["rolled_over_count"],
        }

    if action == "close":
        result = await service.close_day(day)
        if not result.get("ok"):
            await _answer(
                service, callback_id, _failure_alert("Gagal tutup hari", result), show_alert=True
            )
            return result
        await _answer(service, callback_id, "🌙 Hari ditutup. Sampai jumpa besok!")
        if message_id is not None and service.telegram.configured:
            try:
                await service.telegram.edit_message_reply_markup(
                    int(message_id),
                    chat_id=chat_id or service.settings.telegram_chat_id,
                    reply_markup=empty_keyboard(),
                )
            except TelegramError as exc:
                logger.warning("editMessageReplyMarkup failed: %s", exc)
        return {"ok": True, "callback": f"day:close:{day}"}

    await _answer(service, callback_id, "Aksi hari tidak dikenal")
    return {"ok": False, "error": "unknown_callback", "callback": action}


async def _handle_inbox_callback(
    service: TymService,
    action: str,
    callback_id: str,
    chat_id: Any,
) -> dict[str, Any]:
    if action == "list":
        items = service.list_inbox()["items"]
        text = format_inbox_list(items)
        await _answer(service, callback_id, f"📥 {len(items)} item")
        sent = await _send_message(service, chat_id, text)
        return {"ok": sent.get("ok", False), "callback": "inbox:list", "items": items, **sent}

    if action == "weekend":
        result = await service.schedule_inbox_to_weekend()
        if not result.get("ok"):
            await _answer(
                service, callback_id, _failure_alert("Gagal", result), show_alert=True
            )
            return result
        count = result["scheduled_count"]
        target = result["target_date"]
        if count == 0:
            await _answer(
                service,
                callback_id,
                "📥 Inbox kosong." if result.get("message") == "Inbox kosong." else "Tidak ada slot kosong.",
            )
            return {"ok": True, "callback": "inbox:weekend", **result}
        await _answer(
            service, callback_id, f"📅 {count} item → Sabtu {target}"
        )
        lines = [f"📅 *Inbox ke Sabtu ({format_indonesian_date(target)})*"]
        for entry in result["scheduled"]:
            block = entry["block"]
            lines.append(
                f"• {block['start_time']}–{block['end_time']} — "
                f"{escape_markdown(block['title'])}"
            )
        await _send_message(service, chat_id, "\n".join(lines))
        return {"ok": True, "callback": "inbox:weekend", **result}

    await _answer(service, callback_id, "Aksi inbox tidak dikenal")
    return {"ok": False, "error": "unknown_callback", "callback": action}


async def handle_callback(callback: dict[str, Any], service: TymService) -> dict[str, Any]:
    """Route one Telegram callback_query, always answering the query once."""
    if "callback_query" in callback and "id" not in callback:
        callback = callback.get("callback_query") or {}
    callback_id = str(callback.get("id") or "")
    data = str(callback.get("data") or "")
    message = callback.get("message") or {}
    chat = message.get("chat") or {}
    chat_id = chat.get("id") or service.settings.telegram_chat_id
    message_id = message.get("message_id")

    try:
        parts = data.split(":")
        if len(parts) == 3 and parts[0] == "blk":
            try:
                block_id = int(parts[2])
            except ValueError:
                await _answer(service, callback_id, "ID blok tidak valid", show_alert=True)
                return {"ok": False, "error": "invalid_callback", "data": data}
            return await _handle_block_callback(
                service, parts[1], block_id, callback_id, chat_id, message_id
            )
        if len(parts) == 3 and parts[0] == "day":
            return await _handle_day_callback(
                service, parts[1], parts[2], callback_id, chat_id, message_id
            )
        if len(parts) == 2 and parts[0] == "inbox":
            return await _handle_inbox_callback(
                service, parts[1], callback_id, chat_id
            )
        await _answer(service, callback_id, "Aksi tidak dikenal")
        return {"ok": False, "error": "unknown_callback", "data": data}
    except Exception as exc:  # pragma: no cover - defensive boundary
        logger.exception("Callback handling failed for %s", data)
        await _answer(service, callback_id, f"Error: {exc}", show_alert=True)
        return {"ok": False, "error": "internal_error", "message": str(exc)}


def build_status_message(service: TymService, ai: Any | None = None) -> str:
    now = service.now()
    day = now.date().isoformat()
    blocks = service.db.blocks_for_date(day)
    done = sum(1 for block in blocks if block.get("status") == "done")
    inbox_count = service.db.count_unprocessed_inbox()
    log = service.db.get_daily_log(day)
    is_locked = bool(log and log.get("is_locked"))
    if ai is not None:
        ai_active = bool(getattr(ai, "configured", False))
        model = getattr(ai, "model", None) or service.settings.llm_model
    else:
        ai_active = service.settings.llm_configured
        model = service.settings.llm_model
    scheduler_on = service.telegram.configured
    return (
        f"📊 Tym v{__version__} — {format_indonesian_date(day)} {now.strftime('%H:%M')} WIB\n"
        f"🗓 Blok hari ini: {len(blocks)} blok ({done} selesai)\n"
        f"📥 Inbox aktif: {inbox_count}\n"
        f"🔒 Status hari: {'terkunci' if is_locked else 'draft'}\n"
        f"🤖 AI: {'aktif' if ai_active else 'nonaktif'} ({model})\n"
        f"📡 Telegram: {service.settings.telegram_mode}\n"
        f"🔔 Scheduler: {'aktif' if scheduler_on else 'nonaktif'}"
    )


async def handle_slash_command(
    text: str, chat_id: Any, service: TymService, ai: Any | None = None
) -> dict[str, Any]:
    """Handle /today, /now, /inbox, /new, /status, /reset, /start, /help directly."""
    raw = (text or "").strip()
    if not raw.startswith("/"):
        return {"ok": False, "error": "not_a_command"}
    command = raw.split()[0].split("@")[0].lower()

    if command == "/today":
        try:
            result = await service.send_today_card(reply_markup=INBOX_KEYBOARD)
        except TelegramError as exc:
            logger.warning("/today failed: %s", exc)
            return {"ok": False, "error": "telegram_error", "message": str(exc)}
        return {**result, "command": "/today"}

    if command == "/now":
        message = build_now_message(service)
        result = await _send_message(service, chat_id, message)
        return {**result, "command": "/now"}

    if command == "/inbox":
        items = service.list_inbox()["items"]
        message = format_inbox_list(items)
        result = await _send_message(service, chat_id, message)
        return {**result, "command": "/inbox", "items": items}

    if command in ("/reset", "/clear", "/new"):
        cleared = service.db.clear_chat_history(str(chat_id))
        result = await _send_message(
            service,
            chat_id,
            f"🧹 Sesi baru dimulai. Riwayat chat AI dihapus ({cleared} pesan).",
            parse_mode=None,
        )
        return {**result, "command": command, "cleared": cleared}

    if command == "/status":
        message = build_status_message(service, ai)
        result = await _send_message(service, chat_id, message, parse_mode=None)
        return {**result, "command": "/status"}

    if command in ("/start", "/help"):
        message = (
            "👋 *Timo* — asisten time-blocking kamu.\n\n"
            "Perintah langsung:\n"
            "/today — kirim kartu timeline hari ini\n"
            "/now — blok aktif atau berikutnya\n"
            "/inbox — daftar inbox aktif\n"
            "/new — mulai percakapan baru dengan AI\n"
            "/status — status Tym & Timo\n"
            "/help — bantuan ini\n\n"
            "Chat bebas langsung ke Timo untuk atur jadwal, atau pakai tombol "
            "inline di kartu & nudge."
        )
        result = await _send_message(service, chat_id, message)
        return {**result, "command": command}

    result = await _send_message(
        service,
        chat_id,
        "Perintah tidak dikenal. Coba /today, /now, atau /inbox.",
    )
    return {**result, "command": command, "unknown": True}


def _chat_allowed(chat_id: Any, service: TymService) -> bool:
    expected = str(service.settings.telegram_chat_id or "").strip()
    if not expected:
        return True
    return chat_id is not None and str(chat_id) == expected


async def process_update(
    update: dict[str, Any], service: TymService, ai: Any | None = None
) -> dict[str, Any]:
    """Process one Telegram update (message or callback_query)."""
    if not isinstance(update, dict):
        return {"ok": False, "error": "invalid_update"}
    if "callback_query" in update:
        callback = update["callback_query"] or {}
        message = callback.get("message") or {}
        chat_id = (message.get("chat") or {}).get("id")
        if not _chat_allowed(chat_id, service):
            return {"ok": True, "ignored": True, "reason": "chat_not_allowed"}
        return await handle_callback(callback, service)
    if "message" in update:
        message = update["message"] or {}
        chat_id = (message.get("chat") or {}).get("id")
        if not _chat_allowed(chat_id, service):
            return {"ok": True, "ignored": True, "reason": "chat_not_allowed"}
        text = message.get("text") or ""
        if isinstance(text, str) and text.startswith("/"):
            return await handle_slash_command(text, chat_id, service, ai)
        clean_text = text.strip() if isinstance(text, str) else ""
        if clean_text and ai is not None and getattr(ai, "configured", False):
            try:
                result = await ai.handle_message(chat_id, clean_text)
            except Exception as exc:  # keep polling/webhook alive on AI hiccups
                logger.exception("AI chat handling failed")
                result = {"ok": False, "error": "ai_error", "message": str(exc)}
            if result.get("ok"):
                reply = str(result.get("reply") or "").strip() or (
                    "Maaf, aku belum bisa membalas itu."
                )
                sent = await _send_message(
                    service, chat_id, reply, parse_mode=None
                )
            else:
                logger.warning(
                    "AI chat failed: %s", result.get("message") or result.get("error")
                )
                sent = await _send_message(
                    service,
                    chat_id,
                    "Maaf, AI-nya lagi nggak bisa dihubungi. Coba lagi sebentar ya.",
                    parse_mode=None,
                )
            return {**result, "sent": bool(sent.get("ok")), "send_result": sent}
        return {
            "ok": True,
            "ignored": True,
            "reason": "ai_not_configured" if clean_text else "empty_message",
        }
    return {"ok": True, "ignored": True}
