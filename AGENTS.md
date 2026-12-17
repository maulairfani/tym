# AGENTS.md — Tym project guide

Read this before changing anything in this repo. It captures the non-obvious rules
and invariants that future sessions must preserve.

## Project

Tym is a self-hosted personal time-blocking service on a Linux VPS. Its Telegram bot
(Timo) has a **built-in AI chat** (OpenAI-compatible tool-calling) plus deterministic
proactive nudges, inline-button actions, slash commands, and live-updating PNG cards.
External agents (`nanobot`, etc.) can also call the same deterministic core via MCP.
All dates/times/cron use `Asia/Jakarta` (WIB, UTC+7). Standalone v1: no external
calendar sync.

Stack: Python 3.12 (`.python-version`), `uv`, SQLite (`data/tym.db`), FastAPI +
uvicorn, `mcp` **pinned `<2`** (mcp 2.x renamed `FastMCP` to `MCPServer`; do not
bump without migrating), APScheduler 3.x (`<4`), Pillow, httpx.

## Commands

```bash
uv sync --extra dev --python 3.12   # rebuild editable install + deps
uv run pytest                       # full test suite (80+ tests)
uv run ruff check src tests         # lint (line-length 100, target py312)
uv run tym                          # FastAPI + scheduler + Telegram polling
uv run tym-mcp                      # stdio MCP server for nanobot
uv run tym --version; uv run tym-mcp --version
```

Generated/ignored files: `.venv/`, `data/tym.db*`, `tests/sample_card.png`, caches,
`.env`. Never commit secrets or the DB. `.env.example` is the env template.

## Architecture / where things live

- `src/tym/config.py` — `Settings` (pydantic-settings, `.env` at project root),
  `BASE_DIR`, `now()`, `today()`, `db_file()`. Relative `DB_PATH` is anchored at
  the project root (not cwd), so stdio MCP launched by nanobot finds the same DB.
- `src/tym/db.py` — `Database` (short-lived SQLite connections, WAL,
  `foreign_keys=ON`, busy timeout), schema (time_blocks, inbox_items, daily_logs,
  routine_templates, chat_messages), query helpers, template seed,
  `SCHEMA_VERSION` + `PRAGMA user_version`.
- `src/tym/models.py` — enums (`StrEnum`) and Pydantic models used for serialization.
- `src/tym/scheduling.py` — pure time rules (strict HH:MM, 07:00–23:00, overlap,
  free windows, suggested slots, shift/resize).
- `src/tym/service.py` — **central orchestration** (`TymService`). All mutations
  from MCP, callbacks, scheduler, and slash commands must go through it so live card
  sync, conflict checks, and validation stay consistent. Do not duplicate SQL/logic
  in routers or tools.
- `src/tym/renderer.py` — Pillow card renderer + font loading + Indonesian dates.
- `src/tym/telegram_client.py` — async httpx Bot API wrapper, keyboards,
  `escape_markdown` (legacy Markdown), `TelegramError`.
- `src/tym/callbacks.py` — inline callback router, slash commands (including
  `/new`, `/reset`/`/clear`, `/status`), `BOT_COMMANDS` menu definition,
  `process_update(update, service, ai=None)` (chat allowlist; free text routed to
  built-in AI). `callback_data` formats live here; keyboards also live in
  `scheduler.py`.
- `src/tym/ai.py` — `TymAI`: OpenAI-compatible Chat Completions client + tool-calling
  loop over the 7 deterministic service operations, system prompt with current WIB
  time, per-chat SQLite history, plain-text replies. Only parses language; never
  duplicates scheduling/DB logic. OpenCode Go endpoints need `x-opencode-session`
  header (added automatically when `opencode.ai` is in `LLM_BASE_URL`).
- `src/tym/scheduler.py` — 3 touchpoints + `scheduler_tick` + `create_scheduler`.
- `src/tym/mcp_server.py` — 7 FastMCP tools (`get_agenda`, `create_block`,
  `shift_or_resize_block`, `update_block_status`, `capture_inbox`, `list_inbox`,
  `triage_inbox`), lazy `get_service()`/`set_service()` for tests.
- `src/tym/main.py` — `create_app()`, lifespan (MCP session manager, scheduler,
  polling loop or webhook registration), `/health`, `/`, `/telegram/webhook`,
  mounted `/mcp`. `app = create_app()` exists at module level for uvicorn; `tym`
  console script calls `create_app(get_settings())`.
- `tests/conftest.py` — `FakeTelegram` recording fake + fixtures (`service` clock
  defaults to `2026-12-16 10:00 WIB`, Wednesday) + `set_now`, update helpers.

## Scheduling invariants (do not break)

- Active/blocking statuses: `planned`, `locked`, `active`, `done`.
  Non-blocking: `skipped`, `rolled_over`.
- Overlap iff `new_start < existing_end AND new_end > existing_start` (adjacent OK).
- Conflict response: `{"ok": false, "error": "conflict", "conflicting_block": {...},
  "suggested_slots": [...]}` (+ `message`). Never overwrite on conflict.
  `suggested_slots`: up to 3 nearest equal-duration free slots within 07:00–23:00.
- `shift_or_resize_block`: `new_start = start + offset`; `new_end = new_start +
  new_duration` if duration given else `end + offset`. Resets `notified_pre=0` iff
  new start is >10 min in the future (`> 600s`). Validates window/order/overlap.
- `update_block_status`: status in 6 allowed values; `done` with `actual_minutes=None`
  defaults actual to `planned_minutes`.
- `triage_inbox`: `schedule` uses the same conflict-checked creation; only marks item
  `scheduled` if block creation succeeds. `archive` marks archived. Only
  `unprocessed` items are triageable. Missing `target_date` defaults to today WIB.
- Stats in `get_agenda`/renderer: all blocks for the date; completed = status `done`;
  planned/actual minutes summed across all blocks.
- Free windows and create validation window: 07:00–23:00. Card timeline maps
  07:00–22:00 (blocks outside are clipped).

## Database / schema versioning

- Tables: `time_blocks`, `inbox_items`, `daily_logs`, `routine_templates`, plus
  v2 `chat_messages` (id, chat_id, role, content, created_at; index chat_id,id) for
  built-in AI history.
- Seed `routine_templates` only when table is empty: Mon–Fri 09:00–12:00 & 13:30–17:00
  work, Mon–Fri 20:00–21:30 deep work side project, Sat 08:00–11:00 deep work,
  Sun 08:00–10:00 personal weekly review.
- `SCHEMA_VERSION = 2` is stored in SQLite `PRAGMA user_version` (v1 core tables, v2
  adds `chat_messages`). `init_schema()` runs `CREATE TABLE IF NOT EXISTS`, seeds
  templates, stamps older DBs to current (additive migrations), and raises if DB
  `user_version` > `SCHEMA_VERSION`. Bump `SCHEMA_VERSION` on any schema change and
  document it; additive changes still need a migration test (v1→v2 test exists).
- SQLite `CURRENT_TIMESTAMP` is UTC; ordering uses `created_at ASC, id ASC`.
- `daily_logs` flags: `is_locked`, `morning_sent`, `evening_sent`,
  `card_message_id`, `reflection_note`.

## Live card sync (critical)

Any mutation to today's `time_blocks` or `inbox_items` must re-render today's PNG and
call `editMessageMedia` on `daily_logs.card_message_id` if present. This is done by
`TymService.refresh_today_card()` (captions generated by `card_caption`). All service
mutations already call it; new mutation paths must too. `notified_pre` updates also
refresh. If Telegram says the message is missing, service falls back to `sendPhoto`
and updates `card_message_id`. `day:lock` passes updated reply markup; other live
updates omit `reply_markup` to preserve the existing keyboard.
`TelegramClient.configured` requires **both** token and chat id. The stdio MCP process
runs separately from the bot process: it shares SQLite WAL and calls Telegram itself
for card sync, so nanobot's MCP config must pass `TELEGRAM_BOT_TOKEN`,
`TELEGRAM_CHAT_ID`, and an absolute `DB_PATH`.

## Telegram behavior / contracts

- `TELEGRAM_MODE=polling` default (long poll, no SSL needed) or `webhook` with
  `WEBHOOK_BASE_URL` → `setWebhook({base}/telegram/webhook)`. Incoming updates from
  chats other than `TELEGRAM_CHAT_ID` are ignored when configured.
- Touchpoints (minute cron at second 0):
  - Morning at/after `MORNING_PING_TIME` (08:00) when `morning_sent=0`: create draft
    blocks from weekday templates (skip conflicts), list yesterday's `rolled_over`
    blocks as unscheduled rollovers, send DRAFT card via `sendPhoto`, save
    `card_message_id`, set `morning_sent=1`. Keys: `day:lock:{date}`, `inbox:list`.
  - T-10m nudge: status in (`planned`,`locked`), `notified_pre=0`,
    `0 < (start_dt - now) <= 600s`. Text:
    `⏰ 10 menit lagi ({start}–{end}):\n*{title}*`. Keys: `blk:start`,
    `blk:snooze15`, `blk:trim45`, `blk:skip`. Then `notified_pre=1`.
  - Evening at/after `EVENING_PING_TIME` (21:45) when `evening_sent=0`: edit/send final
    card with summary caption (incomplete blocks = planned/locked/active + unprocessed
    inbox). Keys: `day:rollover:{date}`, `inbox:weekend`, `day:close:{date}`.
    Set `evening_sent=1`.
- Callbacks (always answer `answerCallbackQuery` once; alert with `show_alert=true`
  on conflicts/not found): `day:lock:{date}`, `day:rollover:{date}`, `day:close:{date}`,
  `blk:start:{id}`, `blk:done:{id}`, `blk:snooze15:{id}`, `blk:trim45:{id}`,
  `blk:skip:{id}`, `inbox:list`, `inbox:weekend` (next Saturday 30m slots from 09:00;
  if Saturday >=12:00 jump +7 days).
- Built-in AI chat: free text from allowed chat → `TymAI.handle_message` →
  `chat_messages` history + system prompt (WIB now) → LLM tool calls to the 7 service
  operations → plain-text reply sent with `parse_mode=None`. LLM error sends a short
  Indonesian fallback; callbacks/slash never use the LLM. Requires `LLM_API_KEY`;
  `/health` reports `ai_configured`. `/reset` / `/clear` delete chat history.
- Slash commands (no LLM): `/today`
  (new photo + update `card_message_id`), `/now` (active + remaining minutes, else
  next upcoming), `/inbox` (numbered with IDs), `/new` (`/reset`/`/clear` aliases
  clear AI history), `/status` (version/date/blocks/inbox/AI/Telegram/scheduler),
  `/start`/`/help`. Startup registers `BOT_COMMANDS` via Telegram `setMyCommands`
  so the blue Menu / `/` autocomplete shows them.
- Callback data must stay ≤64 bytes. Dynamic text uses legacy Markdown, so escape
  title/content with `escape_markdown`. Captions max 1024 chars, messages 4096.

## Renderer

- 900×1150 RGB PNG; dark slate colors and category colors are exact constants in
  `renderer.py` (`work #3B82F6`, `deep_work #8B5CF6`, `personal #10B981`,
  `routine #64748B`; header pill DRAFT amber `#F59E0B` / LOCKED emerald `#10B981`;
  NOW red `#EF4444`).
- Bundled fonts in `assets/fonts/` (Inter Regular/Bold, JetBrains Mono Regular + OFL
  licenses) are force-included into the wheel via Hatch; `load_font` falls back to
  system fonts/Pillow default. Keep all `.ttf` files in the repo.
- Header 0–170, timeline container y190–1040 (grid maps 07:00–22:00, y212–1022),
  footer 1060–1150 with `Inbox aktif: {n} item` and `Updated HH:MM WIB`.
- NOW line only when `now` (converted to WIB) falls on `block_date` and time is
  within 07:00–22:00. `render_card` returns PNG bytes and optionally writes
  `output_path`; PNG uses `compress_level=1` for speed (~70–90ms warm). Fonts load lazily
  via `lru_cache`.
- `tests/test_renderer.py` writes the sample to `tests/sample_card.png` (ignored).
  Pixel-color assertions exist; keep geometry/colors stable or update tests.

## MCP / main app gotchas

- FastMCP has no version arg; `mcp._mcp_server.version = __version__` in
  `mcp_server.py` makes `initialize.serverInfo.version` report Tym's version. Keep it.
- FastAPI mounts MCP Streamable HTTP at `/mcp` by appending routes from
  `mcp.streamable_http_app()` and running `mcp.session_manager.run()` inside the
  app lifespan. Do not call `streamable_http_app()` separately expecting its own
  lifespan. Local clients must use Host `127.0.0.1:<port>` (DNS rebinding protection
  rejects e.g. `testserver`; tests set the Host header).
- `main.create_app(settings, service=..., ai=..., enable_mcp_http=...,
  enable_scheduler=..., enable_telegram=...)` is injectable for tests; when `ai` is
  omitted it builds `TymAI(service, settings=resolved)`. Module import creates
  `data/tym.db` due to module-level `app = create_app()` (ignored by git). Polling and
  webhook pass `app.state.ai` into `process_update`; lifespan closes the AI HTTP client.
- `scheduler_tick(service, now)` and scheduler `run_*` accept explicit `now` (WIB).
  Tests use `set_now(service, dt)` / `service._clock`; service `today()` follows clock.
  Service methods use `BEGIN IMMEDIATE` transactions for conflict-checked writes.

## Versioning & git rules (important)

- SemVer; current version **0.3.0**, single source of truth `__version__` in
  `src/tym/__init__.py`. `pyproject.toml` uses Hatch dynamic version from that file —
  never hardcode version anywhere else (FastAPI, MCP, health all import `__version__`).
- Runtime surfaces: `tym --version` / `tym-mcp --version`, `/health` (`version`,
  `schema_version`, `ai_configured`), `/` (`version`), OpenAPI `info.version`, MCP
  `serverInfo.version`, package metadata.
- Keep `CHANGELOG.md` (Keep a Changelog) updated for user-visible changes; add under
  `[Unreleased]`, move on release. After bumping `__version__`, reinstall the
  editable package metadata with
  `uv sync --extra dev --python 3.12 --reinstall-package tym` (plain `uv sync` may
  not notice the dynamic version change). Bump version:
  - patch = backward-compatible fixes,
  - minor (0.x can break) = features/breaking changes,
  - major (1.0+) = breaking public contracts (MCP schema, callback data, routes).
- Releases are committed and annotated-tagged `vX.Y.Z` (`v0.1.0`, `v0.1.1`, `v0.2.0`,
  `v0.3.0` exist; repo is pushed to origin). Do not push to `main` unless the owner explicitly
  asks. Deploy target on this VPS: `/opt/tym` on port **8770** (8765/8766/8768 are
  nanobot WebUIs), systemd `tym.service` as user `tym`, DB `/opt/tym/data/tym.db`
  owned `tym:tym`; `/opt/tym/.env` is `640 root:tym` and holds Telegram + LLM creds
  (never print them; current bot is Timo `@timo294bot`, chat id prefilled).
- Keep `README.md` (setup, env, MCP/nanobot config, systemd, versioning policy) and
  this file in sync when behavior/workflow changes. Systemd unit targets `/opt/tym`,
  user `tym`, `/opt/tym/.venv/bin/tym`, writes limited to `/opt/tym/data`.
  Nanobot config template is `deploy/nanobot-config.example.json` (merge under
  `tools.mcpServers.tym` in `~/.nanobot/config.json`).
- `httpx`/`httpcore` loggers are capped at WARNING in `telegram_client.py`/`ai.py`
  because httpx INFO request lines can leak bot tokens; keep that protection.
- Always run `uv run pytest` and `uv run ruff check src tests` after changes; add tests
  alongside behavior changes (use `FakeTelegram` and `httpx.MockTransport`, never real
  Telegram/LLM calls in tests). Do not make live Telegram API calls or commit
  `.env`/DB. No unrelated formatting churn.
