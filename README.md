# Tym — Self-Hosted Telegram Time-Blocking & Productivity Service

Tym is a lightweight, deterministic personal time-blocking service for a Linux VPS.
Its Telegram bot (**Timo**) has a built-in AI chat for natural language scheduling plus
proactive nudges, inline-button actions, slash commands, and live-updating PNG timeline
cards. External agents (`nanobot`, etc.) can also drive the same deterministic core
over **MCP**.

- **Deterministic core:** overlap checks, free-slot suggestions, shifting/trimming,
  status transitions, and scheduler ticks are plain Python + SQLite (no LLM in the loop).
  The built-in AI only parses language and calls these deterministic tools.
- **Timezone:** all dates, cron triggers, and cards use `Asia/Jakarta` (WIB, UTC+7).
- **Hybrid Telegram UX:** free-text chat → built-in Timo AI (OpenAI-compatible
  tool-calling) → same 7 deterministic tools; routine buttons (`Start`, `+15m`,
  `Jadi 45m`, `Skip`, `Lock Day`, `Rollover`, …) and slash commands execute directly
  without LLM roundtrips.
- **Live PNG card:** Pillow renders a 900×1150px dark-slate timeline in well under
  100ms and updates the same Telegram photo in place via `editMessageMedia`.
- **Standalone v1:** no external calendar sync. SQLite at `data/tym.db` with WAL.

## Directory Layout

```text
tym/
├── pyproject.toml
├── .env.example
├── CHANGELOG.md
├── README.md
├── assets/fonts/            # Bundled Inter + JetBrains Mono (.ttf, OFL)
├── data/tym.db              # Auto-created SQLite DB
├── deploy/
│   ├── tym.service          # systemd unit
│   └── nanobot-config.example.json
├── src/tym/
│   ├── config.py            # Env settings, Asia/Jakarta, ping times
│   ├── db.py                # SQLite schema, migrations, query helpers
│   ├── models.py            # Pydantic models & enums
│   ├── scheduling.py        # Overlap, free windows, suggestion, shift/trim
│   ├── renderer.py          # Pillow PNG timeline card (900×1150)
│   ├── telegram_client.py   # Async httpx Telegram Bot API wrapper
│   ├── callbacks.py         # Inline callback router + slash commands + AI routing
│   ├── ai.py                # Built-in Timo AI chat (OpenAI-compatible tool calling)
│   ├── scheduler.py         # Morning / T-10m / Evening proactive engine
│   ├── mcp_server.py        # FastMCP server (7 tools, stdio/HTTP/SSE)
│   ├── service.py           # Shared orchestration + live card sync
│   └── main.py              # FastAPI app, lifespan, polling/webhook, MCP mount
└── tests/
```

## Quick Start

Requirements: Python 3.12+, [uv](https://docs.astral.sh/uv/) (or pip), and a Telegram bot.

```bash
git clone https://github.com/maulairfani/tym.git
cd tym
uv sync --extra dev            # or: uv sync
cp .env.example .env
# edit .env: set TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID
uv run tym
```

`uv run tym` starts:

- FastAPI on `HOST:PORT` (default `127.0.0.1:8765`) with `GET /health` and MCP at `/mcp`
- the APScheduler 1-minute tick (Morning 08:00, T-10m nudges, Evening 21:45 WIB)
- the Telegram long-polling loop (default; no public HTTPS required)

`tym --version` and `tym-mcp --version` print the installed version (currently `0.3.0`).

Health check: `curl http://127.0.0.1:8765/health`

The SQLite database at `data/tym.db` is created and seeded automatically on first run.
Default `routine_templates` (editable in the DB):

| Days | Time | Title | Category |
|---|---|---|---|
| Mon–Fri | 09:00–12:00 | Fokus Kerja (Blok 1) | `work` |
| Mon–Fri | 13:30–17:00 | Fokus Kerja (Blok 2) | `work` |
| Mon–Fri | 20:00–21:30 | Deep Work: Side Project | `deep_work` |
| Sat | 08:00–11:00 | Deep Work: Side Project | `deep_work` |
| Sun | 08:00–10:00 | Weekly Review & Planning | `personal` |

## Configuration (`.env`)

| Variable | Default | Notes |
|---|---|---|
| `TELEGRAM_BOT_TOKEN` | – | From BotFather; required for Telegram features |
| `TELEGRAM_CHAT_ID` | – | Your personal chat id (Tym only accepts updates from this chat when set) |
| `TELEGRAM_MODE` | `polling` | `polling` (long-poll out-of-the-box) or `webhook` |
| `WEBHOOK_BASE_URL` | – | Required for `webhook` mode, e.g. `https://tym.example.com` |
| `HOST` | `127.0.0.1` | FastAPI bind host (keep loopback behind a reverse proxy) |
| `PORT` | `8765` | FastAPI port |
| `DB_PATH` | `data/tym.db` | Relative paths are anchored at the project root |
| `TZ` | `Asia/Jakarta` | All scheduling uses this timezone |
| `MORNING_PING_TIME` | `08:00` | Morning Lock-in once per day at/after this WIB time |
| `EVENING_PING_TIME` | `21:45` | Evening Shutdown once per day at/after this WIB time |
| `LLM_API_KEY` | – | API key for the built-in Timo AI (OpenAI-compatible Chat Completions) |
| `LLM_BASE_URL` | `https://opencode.ai/zen/go/v1` | OpenAI-compatible base URL; `/chat/completions` is appended |
| `LLM_MODEL` | `deepseek-v4.1-flash` | Model name; an `opencode-go/` prefix is stripped automatically |
| `LLM_TIMEOUT_SECONDS` | `60` | Timeout per LLM request |
| `AI_HISTORY_LIMIT` | `12` | Number of recent chat messages sent as context (stored in `chat_messages`) |

For OpenCode Go endpoints, Tym automatically adds the required
`x-opencode-session` header. Any OpenAI-compatible provider (OpenAI, local vLLM,
Ollama OpenAI API, etc.) can be used by setting `LLM_BASE_URL`, `LLM_MODEL`, and
`LLM_API_KEY`. Leave `LLM_API_KEY` empty to disable AI chat; callbacks/slash/MCP keep
working.

Relative `DB_PATH` values are resolved against the project root, so the stdio MCP
server finds the same database even when nanobot launches it from another directory.
For extra safety set an absolute `DB_PATH` in nanobot's MCP config.

### Telegram modes

- **Polling (default):** no public URL or TLS needed. Leave `TELEGRAM_MODE=polling`.
- **Webhook (optional):** expose the app over HTTPS (reverse proxy), set
  `TELEGRAM_MODE=webhook` and `WEBHOOK_BASE_URL=https://your-domain`. On startup Tym
  calls `setWebhook` with `{WEBHOOK_BASE_URL}/telegram/webhook`. Incoming updates are
  handled at `POST /telegram/webhook`. Only `message` and `callback_query` updates are
  requested.

To find your chat id: message your bot once, then check
`https://api.telegram.org/bot<TOKEN>/getUpdates` or ask a user-info bot.

## Telegram UX

### Built-in AI chat (Timo)

Free-text messages from the allowed chat are handled directly by Timo's built-in AI
(`src/tym/ai.py`) — no external agent required. The LLM receives the current WIB
date/time, concise conversation history from SQLite `chat_messages`, and the same 7
deterministic Tym tools used by MCP. It can read the agenda, create/shift/resize/update
blocks, capture/list/triage inbox items, and must respect conflict suggestions from
the deterministic core. Replies are plain text, casual Indonesian, and concise; API
errors produce a friendly fallback message instead of crashing polling.

- Conversation history is per chat id, limited by `AI_HISTORY_LIMIT`, and persists
  across restarts.
- `/reset` (alias `/clear`) clears the AI chat history for that chat.
- Slash commands, inline callbacks, and proactive cards remain deterministic and
  never call an LLM.

### Slash commands & Telegram menu (direct)

On startup Tym registers Timo's command menu via `setMyCommands`, so the blue
**Menu** button / `/` autocomplete in Telegram shows:

- `/start` — start Timo & show short help
- `/today` — renders the latest card, sends it as a new photo, updates `daily_logs.card_message_id`
- `/now` — active block + remaining minutes, or the next upcoming block
- `/inbox` — numbered list of all unprocessed inbox items with IDs
- `/new` — starts a fresh AI conversation (clears chat history; `/reset` and `/clear` aliases also work)
- `/status` — shows Tym version, WIB time, today's blocks, inbox count, AI status/model, Telegram mode, scheduler state
- `/help` — short usage reminder

If Telegram still shows an old menu, close and reopen the chat with Timo (or restart the Telegram app).

### Proactive touchpoints (1-minute tick)

- **Morning Lock-in (08:00 WIB):** drafts blocks from active `routine_templates` for
  today's weekday (skipping conflicts), lists yesterday's `rolled_over` blocks as
  unscheduled rollovers, sends the DRAFT card with buttons `✅ Kunci Jadwal`
  (`day:lock:{date}`) and `📥 Cek Inbox` (`inbox:list`), and saves `card_message_id`.
- **Pre-block nudge (T-10 minutes):** for `planned`/`locked` blocks with
  `notified_pre=0` and `0 < start - now <= 600s`, sends
  `⏰ 10 menit lagi ({start}–{end}):\n*{title}*` with buttons `▶️ Gas Mulai`
  (`blk:start:{id}`), `⏩ +15m` (`blk:snooze15:{id}`), `✂️ Jadi 45m`
  (`blk:trim45:{id}`), `⏭️ Skip` (`blk:skip:{id}`), then sets `notified_pre=1`.
- **Evening Shutdown (21:45 WIB):** updates/sends the final summary card and caption
  listing incomplete blocks + unprocessed inbox items, with buttons `➡️ Rollover
  Belum Selesai` (`day:rollover:{date}`), `📅 Taruh Inbox ke Sabtu`
  (`inbox:weekend`), and `🌙 Tutup Hari` (`day:close:{date}`).

### Inline callbacks (in-place, no LLM)

| Callback | Behavior |
|---|---|
| `day:lock:{date}` | `is_locked=1`, planned blocks → `locked`, re-renders LOCKED card |
| `day:rollover:{date}` | remaining `planned`/`locked` blocks → `rolled_over` (listed tomorrow morning) |
| `day:close:{date}` | marks evening closed, removes inline keyboard |
| `blk:start:{id}` | status `active`, nudge text → `▶️ Sedang berjalan: *{title}* (HH:MM–HH:MM)` + `✅ Selesai` |
| `blk:done:{id}` | status `done` (actual defaults to planned), `✅ Selesai: *{title}*` |
| `blk:snooze15:{id}` | shifts +15m; conflict alerts via `answerCallbackQuery(show_alert=true)` |
| `blk:trim45:{id}` | resizes to 45m; conflict alerts via `answerCallbackQuery` |
| `blk:skip:{id}` | status `skipped`, `⏭️ Di-skip: *{title}*` |
| `inbox:list` | sends the unprocessed inbox list |
| `inbox:weekend` | schedules all unprocessed inbox items into 30m slots on the next Saturday (from 09:00) |

Every mutation to today's blocks or inbox re-renders today's PNG and calls
`editMessageMedia` on `daily_logs.card_message_id` (if present). Blocks use categories
`work`, `deep_work`, `personal`, `routine`; only `planned`, `locked`, `active`, `done`
occupy time. Day window: 07:00–23:00; card timeline: 07:00–22:00 with a red NOW line.

## MCP Server & nanobot Registration

`tym-mcp` (or `python -m tym.mcp_server`) exposes 7 FastMCP tools over stdio by default:

| Tool | Purpose |
|---|---|
| `get_agenda(date="")` | Blocks, free windows, stats, unprocessed inbox count (defaults to today WIB) |
| `create_block(date, title, start_time, end_time, category="work")` | Validate + overlap check + insert (conflict → nearest suggested slots) |
| `shift_or_resize_block(block_id, offset_minutes=0, new_duration_minutes=None)` | Shift/resize with overlap checks; resets `notified_pre` if new start >10m away |
| `update_block_status(block_id, status, actual_minutes=None)` | Change status; `done` defaults actual to planned |
| `capture_inbox(content)` | Add unprocessed inbox item; returns id + count |
| `list_inbox()` | Unprocessed items ordered by `created_at` ASC |
| `triage_inbox(item_id, action, target_date=None, start_time=None, end_time=None, category="personal")` | `schedule` (via conflict-checked block creation) or `archive` |

### nanobot (stdio)

Merge `deploy/nanobot-config.example.json` into `~/.nanobot/config.json` under
`tools.mcpServers` and replace the placeholders:

```json
{
  "tools": {
    "mcpServers": {
      "tym": {
        "command": "/opt/tym/.venv/bin/tym-mcp",
        "args": [],
        "env": {
          "DB_PATH": "/opt/tym/data/tym.db",
          "TZ": "Asia/Jakarta",
          "TELEGRAM_BOT_TOKEN": "PASTE_YOUR_BOT_TOKEN",
          "TELEGRAM_CHAT_ID": "PASTE_YOUR_CHAT_ID"
        }
      }
    }
  }
}
```

Restart nanobot after editing the config. The token/chat id env vars are passed to the
MCP process so MCP mutations made through nanobot can live-update today's Telegram card
via `editMessageMedia`. Keep this config file private (`chmod 600 ~/.nanobot/config.json`).

### Alternative: MCP over HTTP

The FastAPI app mounts a Streamable HTTP MCP endpoint at `http://127.0.0.1:8765/mcp`
(shares the same service and scheduler process). For nanobot you can use:

```json
"tym": { "url": "http://127.0.0.1:8765/mcp" }
```

Standalone HTTP or SSE transport is also possible:

```bash
TYM_MCP_TRANSPORT=streamable-http TYM_MCP_PORT=8766 tym-mcp   # or TYM_MCP_TRANSPORT=sse
```

Keep MCP HTTP bound to localhost; it has no authentication.

## Deployment with systemd

```bash
# On the VPS (Debian/Ubuntu example)
sudo useradd --system --home-dir /opt/tym --shell /usr/sbin/nologin tym
sudo git clone https://github.com/maulairfani/tym.git /opt/tym
cd /opt/tym
sudo uv sync --python 3.12
sudo cp .env.example .env
sudo nano .env                          # token, chat id, etc.
sudo install -d -o tym -g tym /opt/tym/data
sudo chown -R tym:tym /opt/tym
sudo cp deploy/tym.service /etc/systemd/system/tym.service
sudo systemctl daemon-reload
sudo systemctl enable --now tym
sudo journalctl -u tym -f
```

The unit runs `/opt/tym/.venv/bin/tym` as user `tym`, loads `/opt/tym/.env`, restarts
on failure, and only allows writes under `/opt/tym/data` (adjust `ReadWritePaths` if
you change `DB_PATH`). If `uv` is not installed as a system binary, install it first
(`curl -LsSf https://astral.sh/uv/install.sh | sh` and make it available to root) or
create the virtualenv with `python3 -m venv .venv && .venv/bin/pip install -e .`.
The unit uses `/opt/tym`; replace paths if you install elsewhere.

Put the app behind a TLS reverse proxy (Caddy/Nginx) only if you use webhook mode or
want remote access to `/mcp`; the default `127.0.0.1:8765` is loopback-only.

## Versioning & Releases

Tym uses [Semantic Versioning](https://semver.org/): `MAJOR.MINOR.PATCH`.

- **0.x (current):** `MINOR` may include breaking changes to MCP tool schemas, HTTP
  routes, callback data, or DB schema; `PATCH` is backward-compatible bug fixes.
- **1.0+:** MCP tool names/arguments/output shapes, callback data formats, slash
  commands, and HTTP endpoints are treated as the public API; breaking changes bump
  `MAJOR`.
- **Single source of truth:** `__version__` in
  [`src/tym/__init__.py`](src/tym/__init__.py). `pyproject.toml` reads it dynamically
  via Hatch, and runtime surfaces expose the same value:
  - `tym --version` / `tym-mcp --version`
  - `GET /health` (`version`, `schema_version`) and `GET /` (`version`)
  - OpenAPI `info.version` (`/openapi.json`, `/docs`)
  - MCP `initialize` response `serverInfo.version`
  - Python package metadata (`importlib.metadata.version("tym")`)
- **Database schema version:** `SCHEMA_VERSION` in
  [`src/tym/db.py`](src/tym/db.py) is stored in SQLite `PRAGMA user_version`
  (currently `2`: v1 core tables + v2 `chat_messages` for AI history). Fresh and older
  databases are initialized/upgraded automatically via `CREATE TABLE IF NOT EXISTS`;
  Tym refuses to open a database whose `user_version` is newer than the build supports.
  Bump `SCHEMA_VERSION` whenever tables/columns/indexes change.
- **Changelog:** every user-visible change is recorded in
  [`CHANGELOG.md`](CHANGELOG.md) under `Unreleased`; release commits move those entries
  under `[X.Y.Z] - YYYY-MM-DD`.
- **Git releases:** release commits are tagged with annotated SemVer tags
  (`vX.Y.Z`, currently `v0.3.0`). Release checklist:
  1. Update `CHANGELOG.md` and bump `__version__` in `src/tym/__init__.py`.
  2. Run `uv sync --extra dev --python 3.12 --reinstall-package tym` (refresh package
     metadata after the dynamic version bump), then `uv run pytest` and
     `uv run ruff check src tests`.
  3. Commit, then `git tag -a vX.Y.Z -m "Tym vX.Y.Z"`.
  4. Push the branch and tag according to your remote policy (`git push origin vX.Y.Z`).

## Testing

```bash
uv run pytest
```

Tests cover deterministic scheduling/overlap/free windows/conflicts, service and inbox
behavior, live card sync, the proactive scheduler, inline callbacks, slash commands,
built-in AI chat/tool-calling/history (mocked LLM endpoint), Telegram request encoding,
the FastAPI health/webhook/MCP endpoints, versioning/DB migration, and renderer
layout/colors/NOW line. The renderer test writes a sample card to `tests/sample_card.png`.

## Assets & Licenses

Bundled fonts in `assets/fonts/` (with their OFL license files): Inter (Regular/Bold)
and JetBrains Mono (Regular). The renderer falls back to system DejaVu/Liberation fonts
or Pillow's default font if the bundled files are missing.
