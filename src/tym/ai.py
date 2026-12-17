"""Built-in AI chat for Timo using an OpenAI-compatible tool-calling endpoint.

The LLM only parses natural language and chooses deterministic Tym tools; all
time math, validation, conflict checks, and database mutations stay in
``TymService`` (the same core used by MCP and inline callbacks).
"""

from __future__ import annotations

import json
import logging
import uuid
from typing import Any

import httpx

from .models import Category
from .renderer import format_indonesian_date
from .service import TymService, error_result

logger = logging.getLogger(__name__)

# httpx logs request URLs at INFO; keep the built-in AI HTTP client quiet too.
for _http_logger_name in ("httpx", "httpcore"):
    logging.getLogger(_http_logger_name).setLevel(logging.WARNING)


class AIError(RuntimeError):
    """Raised when the LLM endpoint fails or returns an unusable response."""


TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "get_agenda",
            "description": (
                "Read blocks, free windows (07:00-23:00), stats, and unprocessed "
                "inbox count for a date in Asia/Jakarta. Empty date means today."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "date": {
                        "type": "string",
                        "description": "YYYY-MM-DD in WIB, or '' for today.",
                        "default": "",
                    }
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "create_block",
            "description": (
                "Create a time block after overlap validation. Times are strict "
                "HH:MM 24h within 07:00-23:00. On conflict returns conflicting_block "
                "and suggested_slots without overwriting."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "date": {"type": "string", "description": "YYYY-MM-DD (WIB)."},
                    "title": {"type": "string", "description": "Block title."},
                    "start_time": {"type": "string", "description": "HH:MM 24h."},
                    "end_time": {"type": "string", "description": "HH:MM 24h."},
                    "category": {
                        "type": "string",
                        "enum": [c.value for c in Category],
                        "default": "work",
                    },
                },
                "required": ["date", "title", "start_time", "end_time"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "shift_or_resize_block",
            "description": (
                "Shift a block start/end by offset_minutes and/or resize it to "
                "new_duration_minutes. Validates conflicts and suggested slots."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "block_id": {"type": "integer"},
                    "offset_minutes": {"type": "integer", "default": 0},
                    "new_duration_minutes": {
                        "type": "integer",
                        "description": "Optional new duration in minutes.",
                    },
                },
                "required": ["block_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "update_block_status",
            "description": (
                "Update block status: planned, locked, active, done, skipped, or "
                "rolled_over. done defaults actual_minutes to planned_minutes."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "block_id": {"type": "integer"},
                    "status": {
                        "type": "string",
                        "enum": [
                            "planned",
                            "locked",
                            "active",
                            "done",
                            "skipped",
                            "rolled_over",
                        ],
                    },
                    "actual_minutes": {
                        "type": "integer",
                        "description": "Optional actual minutes; defaults to planned for done.",
                    },
                },
                "required": ["block_id", "status"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "capture_inbox",
            "description": (
                "Capture an unscheduled thought/task into the inbox and return "
                "the item id and updated unprocessed count."
            ),
            "parameters": {
                "type": "object",
                "properties": {"content": {"type": "string"}},
                "required": ["content"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_inbox",
            "description": "List all unprocessed inbox items ordered oldest first.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "triage_inbox",
            "description": (
                "Schedule an inbox item into a block (action='schedule', requires "
                "target_date/start_time/end_time) or archive it (action='archive')."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "item_id": {"type": "integer"},
                    "action": {"type": "string", "enum": ["schedule", "archive"]},
                    "target_date": {"type": "string", "description": "YYYY-MM-DD (WIB)."},
                    "start_time": {"type": "string", "description": "HH:MM 24h."},
                    "end_time": {"type": "string", "description": "HH:MM 24h."},
                    "category": {
                        "type": "string",
                        "enum": [c.value for c in Category],
                        "default": "personal",
                    },
                },
                "required": ["item_id", "action"],
            },
        },
    },
]

SYSTEM_PROMPT = """Kamu adalah Timo, asisten manajemen waktu pribadi Irfani di Telegram (Tym).

Waktu sekarang: {now_label} ({now_iso}, Asia/Jakarta/WIB). Hari ini tanggal {today_iso}.

Tugasmu: bantu Irfani mengelola jadwal/time-blocking lewat tools deterministik Tym. Semua data jadwal WAJIB lewat tool; jangan pernah mengarang block id, tanggal, atau jam.

Aturan kerja:
- Sebelum merencanakan, menilai, atau mengubah jadwal, panggil get_agenda dulu.
- Tanggal pakai YYYY-MM-DD (WIB). "hari ini"/"besok" dihitung dari tanggal di atas.
- Jam pakai HH:MM 24 jam; blok hanya dalam rentang 07:00-23:00 dan end setelah start.
- Kategori: work (kerja/admin), deep_work (fokus/creative), personal (istirahat/makan/pribadi), routine (anchor tetap).
- Kalau create_block atau shift mengembalikan error conflict, JANGAN overwrite. Jelaskan bentroknya dan sebutkan suggested_slots yang tersedia.
- Untuk hal yang belum terjadwal, pakai capture_inbox. Untuk memindahkan item inbox ke jadwal pakai triage_inbox action schedule; untuk membuang pakai archive. Pakai list_inbox untuk melihat isi inbox.
- Ubah status blok lewat update_block_status. Kalau selesai, status done (actual_minutes otomatis planned jika tidak disebut).
- Kalau informasi penting kurang (misal tanggal atau jam tidak jelas), tanya singkat dulu sebelum membuat blok.
- Jangan mengaku sudah melakukan sesuatu kalau tool belum berhasil.

Gaya balasan:
- Bahasa Indonesia santai Jakarta, ringkas, 1-3 kalimat pendek.
- Plain text tanpa markdown, tanpa bullet list, tanpa penomoran.
- Setelah aksi berhasil, konfirmasi singkat: judul, tanggal, jam.
- Jangan sebut nama tool internal atau detail teknis database."""


class TymAI:
    """LLM chat loop with deterministic Tym tool calls and SQLite history."""

    def __init__(
        self,
        service: TymService,
        *,
        settings: Any | None = None,
        http_client: httpx.AsyncClient | None = None,
        max_tool_iterations: int = 6,
    ):
        self.service = service
        self.settings = settings or service.settings
        self._http = http_client
        self._owns_http = http_client is None
        self.max_tool_iterations = max_tool_iterations
        self._session_id = uuid.uuid4().hex
        self.model = self.settings.llm_model.strip().removeprefix("opencode-go/")

    @property
    def configured(self) -> bool:
        return bool(
            self.settings.llm_api_key.strip()
            and self.settings.llm_base_url.strip()
            and self.model
        )

    async def _get_http(self) -> httpx.AsyncClient:
        if self._http is None or getattr(self._http, "is_closed", False):
            self._http = httpx.AsyncClient(timeout=self.settings.llm_timeout_seconds)
            self._owns_http = True
        return self._http

    async def close(self) -> None:
        if self._http is not None and self._owns_http and not self._http.is_closed:
            await self._http.aclose()
        self._http = None

    def _system_prompt(self) -> str:
        now = self.service.now()
        return SYSTEM_PROMPT.format(
            now_label=f"{format_indonesian_date(now.date().isoformat())} {now.strftime('%H:%M')} WIB",
            now_iso=now.isoformat(timespec="minutes"),
            today_iso=now.date().isoformat(),
        )

    async def _chat_completion(self, messages: list[dict[str, Any]]) -> dict[str, Any]:
        base_url = self.settings.llm_base_url.rstrip("/")
        url = f"{base_url}/chat/completions"
        headers = {
            "Authorization": f"Bearer {self.settings.llm_api_key.strip()}",
            "Content-Type": "application/json",
        }
        if "opencode.ai" in base_url:
            headers["x-opencode-session"] = self._session_id
        payload = {
            "model": self.model,
            "messages": messages,
            "tools": TOOL_DEFINITIONS,
            "tool_choice": "auto",
            "temperature": 0.2,
        }
        http = await self._get_http()
        try:
            response = await http.post(
                url,
                headers=headers,
                json=payload,
                timeout=self.settings.llm_timeout_seconds,
            )
        except httpx.HTTPError as exc:
            raise AIError(f"network error: {exc}") from exc
        try:
            data = response.json()
        except ValueError as exc:
            raise AIError(f"invalid JSON response (HTTP {response.status_code})") from exc
        if response.status_code >= 400:
            error = data.get("error") if isinstance(data, dict) else None
            if isinstance(error, dict):
                description = error.get("message") or str(error)
            else:
                description = str(error or f"HTTP {response.status_code}")
            raise AIError(f"LLM request failed ({response.status_code}): {description}")
        choices = data.get("choices") if isinstance(data, dict) else None
        if not choices or not isinstance(choices, list):
            raise AIError("LLM response has no choices")
        message = choices[0].get("message") if isinstance(choices[0], dict) else None
        if not isinstance(message, dict):
            raise AIError("LLM response has no message")
        return message

    async def _execute_tool(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        try:
            if name == "get_agenda":
                return self.service.get_agenda(str(args.get("date") or ""))
            if name == "create_block":
                return await self.service.create_block(
                    str(args.get("date") or ""),
                    str(args.get("title") or ""),
                    str(args.get("start_time") or ""),
                    str(args.get("end_time") or ""),
                    str(args.get("category") or "work"),
                )
            if name == "shift_or_resize_block":
                block_id = int(args["block_id"])
                offset = int(args.get("offset_minutes") or 0)
                raw_duration = args.get("new_duration_minutes")
                duration = int(raw_duration) if raw_duration is not None else None
                return await self.service.shift_or_resize_block(
                    block_id, offset, duration
                )
            if name == "update_block_status":
                block_id = int(args["block_id"])
                status = str(args.get("status") or "")
                raw_actual = args.get("actual_minutes")
                actual = int(raw_actual) if raw_actual is not None else None
                return await self.service.update_block_status(block_id, status, actual)
            if name == "capture_inbox":
                return await self.service.capture_inbox(str(args.get("content") or ""))
            if name == "list_inbox":
                return self.service.list_inbox()
            if name == "triage_inbox":
                item_id = int(args["item_id"])
                action = str(args.get("action") or "")
                target_date = args.get("target_date")
                start_time = args.get("start_time")
                end_time = args.get("end_time")
                category = str(args.get("category") or "personal")
                return await self.service.triage_inbox(
                    item_id,
                    action,
                    target_date=str(target_date) if target_date else None,
                    start_time=str(start_time) if start_time else None,
                    end_time=str(end_time) if end_time else None,
                    category=category,
                )
        except (KeyError, TypeError, ValueError) as exc:
            return error_result("validation_error", f"Invalid tool arguments: {exc}")
        except Exception as exc:  # never let a tool bug kill the chat loop
            logger.exception("AI tool %s failed", name)
            return error_result("tool_error", str(exc))
        return error_result("unknown_tool", f"Unknown tool: {name}")

    async def handle_message(
        self, chat_id: str | int, text: str
    ) -> dict[str, Any]:
        """Run one chat turn for ``chat_id``; persist history and return reply text."""
        clean_text = str(text).strip()
        if not clean_text:
            return error_result("validation_error", "message must not be empty")
        if not self.configured:
            return error_result(
                "ai_not_configured",
                "LLM_API_KEY / LLM_BASE_URL / LLM_MODEL is not configured",
            )

        chat_key = str(chat_id)
        history_limit = max(0, int(self.settings.ai_history_limit))
        history = (
            self.service.db.get_chat_messages(chat_key, limit=history_limit)
            if history_limit
            else []
        )
        self.service.db.add_chat_message(chat_key, "user", clean_text)

        messages: list[dict[str, Any]] = [
            {"role": "system", "content": self._system_prompt()},
            *({"role": item["role"], "content": item["content"]} for item in history),
            {"role": "user", "content": clean_text},
        ]
        tool_log: list[dict[str, Any]] = []

        for _ in range(max(1, int(self.max_tool_iterations))):
            try:
                assistant_message = await self._chat_completion(messages)
            except AIError as exc:
                logger.warning("Tym AI request failed: %s", exc)
                return error_result("ai_error", str(exc))

            tool_calls = assistant_message.get("tool_calls") or []
            if not tool_calls:
                reply = str(assistant_message.get("content") or "").strip()
                if not reply:
                    reply = "Aku belum bisa memproses itu, coba ulangi dengan kalimat lain ya."
                self.service.db.add_chat_message(chat_key, "assistant", reply)
                return {"ok": True, "reply": reply, "tool_calls": tool_log}

            clean_calls: list[dict[str, Any]] = []
            for index, call in enumerate(tool_calls):
                if not isinstance(call, dict):
                    continue
                function = call.get("function") or {}
                clean_calls.append(
                    {
                        "id": call.get("id") or f"call_{index}",
                        "type": call.get("type") or "function",
                        "function": {
                            "name": function.get("name") or "",
                            "arguments": function.get("arguments") or "{}",
                        },
                    }
                )
            if not clean_calls:
                break

            messages.append(
                {
                    "role": "assistant",
                    "content": assistant_message.get("content") or None,
                    "tool_calls": clean_calls,
                }
            )
            for call in clean_calls:
                function = call["function"]
                name = function["name"]
                raw_arguments = function["arguments"]
                arguments: Any
                try:
                    arguments = (
                        json.loads(raw_arguments)
                        if isinstance(raw_arguments, str)
                        else raw_arguments
                    )
                except json.JSONDecodeError:
                    arguments = None
                if not isinstance(arguments, dict):
                    result = error_result(
                        "validation_error",
                        f"Invalid JSON arguments for {name}: {raw_arguments}",
                    )
                else:
                    result = await self._execute_tool(name, arguments)
                tool_log.append(
                    {
                        "name": name,
                        "arguments": arguments if isinstance(arguments, dict) else raw_arguments,
                        "ok": bool(result.get("ok", True)),
                        "error": result.get("error"),
                    }
                )
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": call["id"],
                        "content": json.dumps(result, ensure_ascii=False),
                    }
                )

        fallback = (
            "Maaf, aku belum selesai memproses itu. Coba dipecah jadi langkah yang "
            "lebih kecil ya."
        )
        self.service.db.add_chat_message(chat_key, "assistant", fallback)
        return {
            "ok": True,
            "reply": fallback,
            "tool_calls": tool_log,
            "truncated": True,
        }
