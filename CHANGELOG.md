# Changelog

All notable changes to Tym are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.3.0] - 2026-12-17

### Added

- Telegram slash-command menu: on startup Tym registers `setMyCommands` with
  `/start`, `/today`, `/now`, `/inbox`, `/new`, `/status`, `/help` (Indonesian
  descriptions), so the blue Menu / `/` autocomplete shows Timo's commands like
  nanobot's menu.
- `/new` command (plus `/reset` and `/clear` aliases) starts a fresh AI conversation
  by clearing `chat_messages` for that chat.
- `/status` command reports Tym version, current WIB date/time, today's block count,
  unprocessed inbox count, lock state, AI status/model, Telegram mode, and scheduler
  state.
- `TelegramClient.set_my_commands` / `get_my_commands` helpers and tests.

## [0.2.0] - 2026-12-17

### Added

- Built-in Timo AI chat: free-text Telegram messages are handled inside Tym via an
  OpenAI-compatible Chat Completions endpoint with tool calling against the same 7
  deterministic operations (`src/tym/ai.py`). No external agent (nanobot) is required
  for natural-language scheduling.
- Conversation history persisted per chat in the new `chat_messages` table
  (DB schema v2, `SCHEMA_VERSION = 2`), bounded by `AI_HISTORY_LIMIT`; `/reset` and
  `/clear` slash commands clear history.
- LLM configuration: `LLM_API_KEY`, `LLM_BASE_URL` (default OpenCode Go
  `https://opencode.ai/zen/go/v1`), `LLM_MODEL` (default `deepseek-v4.1-flash`),
  `LLM_TIMEOUT_SECONDS`, `AI_HISTORY_LIMIT`. OpenCode Go session affinity header is
  added automatically. `/health` exposes `ai_configured`.
- Guardrails in the built-in AI: always read agenda before planning, never overwrite
  conflicts (returns `conflicting_block` + `suggested_slots` to the model), plain-text
  casual Indonesian replies, graceful fallback when the LLM endpoint fails.
- Tests for AI direct replies, history limits, tool calling (create/conflict/multiple
  calls/malformed args), max iterations, API errors, routing, `/reset`, and v1→v2 DB
  migration.

## [0.1.1] - 2026-12-17

### Fixed

- Prevent Telegram bot tokens from leaking into logs: `httpx`/`httpcore` request
  loggers are capped at WARNING because their INFO request lines include the full
  Bot API URL (and therefore the bot token).

## [0.1.0] - 2026-12-16

### Added

- Deterministic scheduling core: strict HH:MM validation, 07:00–23:00 day window,
  half-open overlap checks, active-status conflict rules, free-window calculation,
  nearest equal-duration suggested slots (up to 3), block shifting/trimming, and
  `notified_pre` reset when a shifted start is more than 10 minutes away.
- SQLite persistence (`data/tym.db`) with WAL mode, foreign keys, `PRAGMA
  user_version` schema versioning (schema v1), and seeded routine templates for
  weekday work blocks, weekday evening deep work, weekend deep work, and a Sunday
  weekly review.
- FastMCP server exposing 7 tools (`get_agenda`, `create_block`,
  `shift_or_resize_block`, `update_block_status`, `capture_inbox`, `list_inbox`,
  `triage_inbox`) over stdio, Streamable HTTP, and SSE; nanobot config template in
  `deploy/nanobot-config.example.json`.
- Pillow timeline card renderer (900×1150 PNG) with bundled Inter and JetBrains
  Mono fonts, DRAFT/LOCKED status pills, progress summary, proportional category
  blocks with status tags, WIB NOW line, and inbox/footer metadata.
- Async Telegram Bot API client with inline keyboards, long-polling loop, optional
  webhook mode, and in-place card updates via `editMessageMedia`.
- Proactive 1-minute APScheduler engine: Morning Lock-in (08:00 WIB), T-10 minute
  pre-block nudges, and Evening Shutdown (21:45 WIB) with rollover handling.
- Inline callback handlers (`day:lock`, `day:rollover`, `day:close`, `blk:start`,
  `blk:done`, `blk:snooze15`, `blk:trim45`, `blk:skip`, `inbox:list`,
  `inbox:weekend`) and direct slash commands (`/today`, `/now`, `/inbox`, `/help`).
- FastAPI entrypoint with `/health`, `/`, `/telegram/webhook`, and `/mcp`, plus
  systemd unit in `deploy/tym.service` and setup documentation in `README.md`.
- Explicit versioning: single-source SemVer in `src/tym/__init__.py`, dynamic
  pyproject version, version exposed via `/health`, `/`, OpenAPI, MCP
  `serverInfo`, and CLI `--version` flags for `tym` and `tym-mcp`.
- Test suite covering scheduling rules, service/inbox behavior, live card sync,
  scheduler touchpoints, callbacks, slash commands, Telegram request encoding,
  FastAPI endpoints, MCP schemas/tools, renderer output, and versioning.

[Unreleased]: https://github.com/maulairfani/tym/compare/v0.3.0...HEAD
[0.3.0]: https://github.com/maulairfani/tym/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/maulairfani/tym/compare/v0.1.1...v0.2.0
[0.1.1]: https://github.com/maulairfani/tym/compare/v0.1.0...v0.1.1
[0.1.0]: https://github.com/maulairfani/tym/releases/tag/v0.1.0
