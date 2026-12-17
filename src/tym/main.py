"""FastAPI entrypoint: lifespan wires APScheduler, Telegram polling/webhook, MCP."""

from __future__ import annotations

import asyncio
import logging
import sys
from contextlib import asynccontextmanager, suppress

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from . import __version__
from . import mcp_server as mcp_module
from .ai import TymAI
from .callbacks import BOT_COMMANDS, process_update
from .config import Settings, get_settings
from .db import Database
from .scheduler import create_scheduler
from .service import TymService
from .telegram_client import TelegramClient, TelegramError

logger = logging.getLogger(__name__)


async def telegram_polling_loop(
    service: TymService, ai: TymAI | None = None
) -> None:
    """Long-poll Telegram getUpdates and dispatch commands/callbacks/chat."""
    offset: int | None = None
    logger.info("Telegram polling loop started")
    while True:
        try:
            updates = await service.telegram.get_updates(offset=offset, timeout=25)
        except asyncio.CancelledError:
            raise
        except TelegramError as exc:
            logger.warning("Telegram getUpdates failed: %s", exc)
            await asyncio.sleep(3)
            continue
        except Exception:
            logger.exception("Unexpected Telegram polling error")
            await asyncio.sleep(3)
            continue

        for update in updates:
            update_id = update.get("update_id")
            if isinstance(update_id, int):
                offset = update_id + 1
            try:
                await process_update(update, service, ai)
            except Exception:
                logger.exception("Failed to process Telegram update %s", update_id)
        if not updates:
            await asyncio.sleep(0.2)


def create_app(
    settings: Settings | None = None,
    *,
    service: TymService | None = None,
    ai: TymAI | None = None,
    enable_mcp_http: bool = True,
    enable_scheduler: bool = True,
    enable_telegram: bool = True,
) -> FastAPI:
    """Build the FastAPI application. Mostly injectable for tests."""
    if service is None:
        resolved = settings or get_settings()
        db = Database(resolved.db_file())
        db.init_schema()
        telegram = TelegramClient(
            resolved.telegram_bot_token,
            resolved.telegram_chat_id,
        )
        service = TymService(db, resolved, telegram)
    else:
        resolved = service.settings
    if ai is None:
        ai = TymAI(service, settings=resolved)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.service = service
        app.state.settings = resolved
        app.state.ai = ai

        mcp_context = None
        if enable_mcp_http:
            mcp_module.set_service(service)
            mcp_context = mcp_module.mcp.session_manager.run()
            await mcp_context.__aenter__()

        scheduler = None
        polling_task: asyncio.Task | None = None
        try:
            if enable_scheduler:
                scheduler = create_scheduler(service)
                scheduler.start()
                app.state.scheduler = scheduler

            if enable_telegram and service.telegram.configured:
                try:
                    await service.telegram.set_my_commands(BOT_COMMANDS)
                    logger.info(
                        "Registered Telegram command menu (%d commands)",
                        len(BOT_COMMANDS),
                    )
                except TelegramError as exc:
                    logger.warning("Failed to register Telegram command menu: %s", exc)
                if resolved.telegram_mode == "webhook":
                    if resolved.webhook_base_url:
                        webhook_url = (
                            resolved.webhook_base_url.rstrip("/") + "/telegram/webhook"
                        )
                        try:
                            await service.telegram.set_webhook(webhook_url)
                            logger.info("Telegram webhook set to %s", webhook_url)
                        except TelegramError as exc:
                            logger.warning("Failed to set Telegram webhook: %s", exc)
                    else:
                        logger.warning(
                            "TELEGRAM_MODE=webhook but WEBHOOK_BASE_URL is empty"
                        )
                else:
                    polling_task = asyncio.create_task(
                        telegram_polling_loop(service, ai),
                        name="tym-telegram-polling",
                    )
                    app.state.polling_task = polling_task
            elif enable_telegram:
                logger.info("Telegram bot not configured; polling/webhook disabled")

            yield
        finally:
            if polling_task is not None:
                polling_task.cancel()
                with suppress(asyncio.CancelledError):
                    await polling_task
            if scheduler is not None:
                scheduler.shutdown(wait=False)
            close_ai = getattr(ai, "close", None)
            if callable(close_ai):
                close_ai_result = close_ai()
                if asyncio.iscoroutine(close_ai_result):
                    await close_ai_result
            await service.telegram.close()
            if mcp_context is not None:
                await mcp_context.__aexit__(None, None, None)

    app = FastAPI(
        title="Tym",
        version=__version__,
        description="Self-hosted Telegram time-blocking & productivity service",
        lifespan=lifespan,
    )
    app.state.service = service
    app.state.settings = resolved
    app.state.ai = ai

    @app.get("/")
    async def root() -> dict:
        return {
            "name": "tym",
            "version": __version__,
            "health": "/health",
            "mcp": "/mcp" if enable_mcp_http else None,
            "telegram_mode": resolved.telegram_mode,
        }

    @app.get("/health")
    async def health() -> dict:
        svc: TymService = app.state.service
        scheduler = getattr(app.state, "scheduler", None)
        return {
            "status": "ok",
            "service": "tym",
            "version": __version__,
            "schema_version": svc.db.schema_version(),
            "date": svc.today(),
            "time_wib": svc.now().isoformat(),
            "timezone": resolved.tz,
            "telegram_mode": resolved.telegram_mode,
            "telegram_configured": svc.telegram.configured,
            "ai_configured": bool(getattr(app.state.ai, "configured", False)),
            "scheduler_running": bool(scheduler and scheduler.running),
        }

    @app.post("/telegram/webhook")
    async def telegram_webhook(request: Request) -> JSONResponse:
        try:
            update = await request.json()
        except Exception:
            return JSONResponse({"ok": False, "error": "invalid_json"}, status_code=400)
        try:
            await process_update(update, app.state.service, app.state.ai)
        except Exception:
            logger.exception("Webhook update processing failed")
        return JSONResponse({"ok": True})

    if enable_mcp_http:
        mcp_starlette = mcp_module.mcp.streamable_http_app()
        # Mount Streamable HTTP MCP route (/mcp). Its session manager lifespan
        # is entered explicitly above inside FastAPI's lifespan.
        for route in mcp_starlette.routes:
            app.router.routes.append(route)

    return app


app = create_app()


def main() -> None:
    """Entrypoint for the ``tym`` console script."""
    if "--version" in sys.argv[1:] or "-V" in sys.argv[1:]:
        print(f"tym {__version__}")
        return
    settings = get_settings()
    uvicorn.run(
        create_app(settings),
        host=settings.host,
        port=settings.port,
        log_level="info",
    )


if __name__ == "__main__":
    main()
