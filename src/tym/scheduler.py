"""Proactive 3-touchpoint engine: Morning Lock-in, T-10m nudges, Evening Shutdown."""

from __future__ import annotations

import logging
from datetime import datetime, time, timedelta
from typing import Any

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger

from .renderer import format_indonesian_date
from .scheduling import parse_time
from .service import TymService
from .telegram_client import TelegramError, escape_markdown, inline_keyboard

logger = logging.getLogger(__name__)

MAX_CAPTION = 1024


def _fit_caption(text: str) -> str:
    if len(text) <= MAX_CAPTION:
        return text
    return text[: MAX_CAPTION - 1].rstrip() + "…"


def nudge_keyboard(block_id: int) -> dict:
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


def morning_keyboard(day: str) -> dict:
    return inline_keyboard(
        [
            [
                ("✅ Kunci Jadwal", f"day:lock:{day}"),
                ("📥 Cek Inbox", "inbox:list"),
            ]
        ]
    )


def evening_keyboard(day: str) -> dict:
    return inline_keyboard(
        [
            [("➡️ Rollover Belum Selesai", f"day:rollover:{day}")],
            [("📅 Taruh Inbox ke Sabtu", "inbox:weekend")],
            [("🌙 Tutup Hari", f"day:close:{day}")],
        ]
    )


def _combine_local(now: datetime, block_date: str, hhmm: str) -> datetime:
    minutes = parse_time(hhmm)
    hour, minute = divmod(minutes, 60)
    return datetime.combine(
        datetime.fromisoformat(block_date).date(), time(hour, minute), tzinfo=now.tzinfo
    )


async def run_morning_lockin(
    service: TymService, now: datetime | None = None
) -> dict[str, Any]:
    """08:00 WIB: draft blocks from routines, mention rollovers, send DRAFT card."""
    now = (now or service.now()).astimezone(service.settings.zone)
    day = now.date().isoformat()
    if not service.telegram.configured:
        return {"ok": False, "error": "telegram_not_configured"}
    log = service.db.upsert_daily_log(day)
    if log.get("morning_sent"):
        return {"ok": True, "skipped": True, "reason": "morning_already_sent", "date": day}

    templates = service.db.routine_templates_for_day(now.weekday())
    created: list[dict[str, Any]] = []
    conflicts: list[dict[str, Any]] = []
    for template in templates:
        result = await service.create_block(
            day,
            template["title"],
            template["start_time"],
            template["end_time"],
            template["category"],
            refresh=False,
        )
        if result.get("ok"):
            created.append(result["block"])
        else:
            conflicts.append(result)

    yesterday = (now.date() - timedelta(days=1)).isoformat()
    rolled = [
        block
        for block in service.db.blocks_for_date(yesterday)
        if block["status"] == "rolled_over"
    ]

    snapshot = service.card_snapshot(day, now=now)
    lines = [f"🌅 *Morning Lock-in — {format_indonesian_date(day)}*"]
    if created:
        lines.append(f"📝 {len(created)} blok draft disiapkan dari rutinitas.")
    else:
        lines.append("📝 Tidak ada blok rutinitas baru untuk hari ini.")
    if rolled:
        lines.append("")
        lines.append("♻️ *Rollover belum dijadwalkan:*")
        for block in sorted(rolled, key=lambda b: (b["start_time"], b["id"])):
            lines.append(
                f"• {escape_markdown(block['title'])} "
                f"({block['start_time']}–{block['end_time']})"
            )
        lines.append("Minta nanobot untuk menjadwalkan ulang item di atas.")
    caption = _fit_caption("\n".join(lines))

    try:
        message = await service.telegram.send_photo(
            snapshot["png"],
            chat_id=service.settings.telegram_chat_id,
            caption=caption,
            reply_markup=morning_keyboard(day),
        )
    except TelegramError as exc:
        logger.warning("Morning lock-in send failed: %s", exc)
        return {"ok": False, "error": "telegram_error", "message": str(exc), "date": day}

    message_id = message.get("message_id") if isinstance(message, dict) else None
    fields: dict[str, Any] = {"morning_sent": 1}
    if message_id is not None:
        fields["card_message_id"] = int(message_id)
    service.db.update_daily_log(day, fields)
    return {
        "ok": True,
        "date": day,
        "created_count": len(created),
        "conflict_count": len(conflicts),
        "rolled_over_count": len(rolled),
        "message_id": message_id,
    }


async def run_pre_block_nudges(
    service: TymService, now: datetime | None = None
) -> list[dict[str, Any]]:
    """Send T-10m nudges for planned/locked blocks not yet notified."""
    if not service.telegram.configured:
        return []
    now = (now or service.now()).astimezone(service.settings.zone)
    day = now.date().isoformat()
    blocks = service.db.blocks_for_date(day)
    sent: list[dict[str, Any]] = []
    for block in blocks:
        if block["status"] not in ("planned", "locked"):
            continue
        if int(block.get("notified_pre") or 0) != 0:
            continue
        start_dt = _combine_local(now, day, block["start_time"])
        delta_seconds = (start_dt - now).total_seconds()
        if not (0 < delta_seconds <= 600):
            continue
        text = (
            f"⏰ 10 menit lagi ({block['start_time']}–{block['end_time']}):\n"
            f"*{escape_markdown(block['title'])}*"
        )
        try:
            message = await service.telegram.send_message(
                text,
                chat_id=service.settings.telegram_chat_id,
                reply_markup=nudge_keyboard(block["id"]),
            )
        except TelegramError as exc:
            logger.warning("Nudge send failed for block %s: %s", block["id"], exc)
            continue
        await service.mark_block_notified(block["id"], 1, refresh=True)
        sent.append(
            {
                "block_id": block["id"],
                "message_id": message.get("message_id") if isinstance(message, dict) else None,
            }
        )
    return sent


def build_evening_caption(day: str, snapshot: dict[str, Any]) -> str:
    blocks = snapshot["blocks"]
    incomplete = [
        block for block in blocks if block["status"] in ("planned", "locked", "active")
    ]
    done_count = sum(1 for block in blocks if block["status"] == "done")
    inbox_items = snapshot["inbox_items"]
    lines = [
        f"🌙 *Evening Shutdown — {format_indonesian_date(day)}*",
        f"✅ {done_count}/{len(blocks)} blok selesai.",
    ]
    if incomplete:
        lines.append("")
        lines.append("⏳ *Belum selesai:*")
        for block in sorted(incomplete, key=lambda b: (b["start_time"], b["id"])):
            lines.append(
                f"• {escape_markdown(block['title'])} "
                f"({block['start_time']}–{block['end_time']})"
            )
    else:
        lines.append("🎉 Semua blok selesai!")
    lines.append("")
    if inbox_items:
        lines.append(f"📥 *Inbox belum diproses ({len(inbox_items)}):*")
        shown = 0
        for item in inbox_items:
            content = str(item["content"]).replace("\n", " ").strip()
            if len(content) > 80:
                content = content[:79].rstrip() + "…"
            candidate = "\n".join(
                [*lines, f"• {escape_markdown(content)}"]
            )
            if len(candidate) > MAX_CAPTION - 80:
                remaining = len(inbox_items) - shown
                lines.append(f"… dan {remaining} item lainnya")
                break
            lines.append(f"• {escape_markdown(content)}")
            shown += 1
    else:
        lines.append("📥 Inbox bersih.")
    return _fit_caption("\n".join(lines))


async def run_evening_shutdown(
    service: TymService, now: datetime | None = None
) -> dict[str, Any]:
    """21:45 WIB: final summary card + incomplete/inbox caption + action buttons."""
    now = (now or service.now()).astimezone(service.settings.zone)
    day = now.date().isoformat()
    if not service.telegram.configured:
        return {"ok": False, "error": "telegram_not_configured"}
    log = service.db.upsert_daily_log(day)
    if log.get("evening_sent"):
        return {"ok": True, "skipped": True, "reason": "evening_already_sent", "date": day}

    snapshot = service.card_snapshot(day, now=now)
    caption = build_evening_caption(day, snapshot)
    keyboard = evening_keyboard(day)
    message_id = log.get("card_message_id")
    if message_id is None and snapshot.get("daily_log"):
        message_id = snapshot["daily_log"].get("card_message_id")

    new_message_id: int | None = int(message_id) if message_id else None
    delivered = False
    if new_message_id is not None:
        try:
            await service.telegram.edit_message_media(
                new_message_id,
                snapshot["png"],
                chat_id=service.settings.telegram_chat_id,
                caption=caption,
                reply_markup=keyboard,
            )
            delivered = True
        except TelegramError as exc:
            logger.warning(
                "Evening editMessageMedia failed (%s); trying a fresh photo", exc
            )
    if not delivered:
        try:
            message = await service.telegram.send_photo(
                snapshot["png"],
                chat_id=service.settings.telegram_chat_id,
                caption=caption,
                reply_markup=keyboard,
            )
            if isinstance(message, dict) and message.get("message_id") is not None:
                new_message_id = int(message["message_id"])
            delivered = True
        except TelegramError as exc:
            logger.warning("Evening summary send failed: %s", exc)
            return {"ok": False, "error": "telegram_error", "message": str(exc), "date": day}

    fields: dict[str, Any] = {"evening_sent": 1}
    if new_message_id is not None:
        fields["card_message_id"] = new_message_id
    service.db.update_daily_log(day, fields)
    inbox_count = len(snapshot["inbox_items"])
    incomplete_count = sum(
        1
        for block in snapshot["blocks"]
        if block["status"] in ("planned", "locked", "active")
    )
    return {
        "ok": True,
        "date": day,
        "message_id": new_message_id,
        "incomplete_count": incomplete_count,
        "inbox_count": inbox_count,
        "caption": caption,
    }


async def scheduler_tick(
    service: TymService, now: datetime | None = None
) -> dict[str, Any]:
    """One deterministic scheduler tick (runs every minute)."""
    current = now or service.now()
    if current.tzinfo is None:
        current = current.replace(tzinfo=service.settings.zone)
    current = current.astimezone(service.settings.zone)
    day = current.date().isoformat()
    summary: dict[str, Any] = {
        "date": day,
        "morning": None,
        "nudges": [],
        "evening": None,
        "errors": [],
    }
    if not service.telegram.configured:
        summary["skipped"] = "telegram_not_configured"
        return summary

    service.db.upsert_daily_log(day)

    try:
        log = service.db.get_daily_log(day)
        if (
            log
            and not log.get("morning_sent")
            and current.time() >= service.settings.morning_ping()
        ):
            summary["morning"] = await run_morning_lockin(service, current)
    except Exception as exc:  # keep the scheduler alive on any failure
        logger.exception("Morning lock-in tick failed")
        summary["errors"].append(f"morning: {exc}")

    try:
        summary["nudges"] = await run_pre_block_nudges(service, current)
    except Exception as exc:
        logger.exception("Pre-block nudge tick failed")
        summary["errors"].append(f"nudges: {exc}")

    try:
        log = service.db.get_daily_log(day)
        if (
            log
            and not log.get("evening_sent")
            and current.time() >= service.settings.evening_ping()
        ):
            summary["evening"] = await run_evening_shutdown(service, current)
    except Exception as exc:
        logger.exception("Evening shutdown tick failed")
        summary["errors"].append(f"evening: {exc}")

    return summary


def create_scheduler(service: TymService) -> AsyncIOScheduler:
    """Create (but do not start) the APScheduler AsyncIOScheduler instance."""
    scheduler = AsyncIOScheduler(timezone=service.settings.zone)

    async def _tick_job() -> None:
        try:
            await scheduler_tick(service)
        except Exception:  # pragma: no cover - safety net
            logger.exception("Scheduler tick crashed")

    scheduler.add_job(
        _tick_job,
        CronTrigger(minute="*", second=0, timezone=service.settings.zone),
        id="tym-minute-tick",
        name="Tym 1-minute tick",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
        misfire_grace_time=30,
    )
    return scheduler
