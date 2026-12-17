"""SQLite connection management, schema bootstrap, and query helpers."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

# Bump when the SQLite schema changes; stored in PRAGMA user_version.
# v1: time_blocks, inbox_items, daily_logs, routine_templates
# v2: + chat_messages (built-in AI conversation history)
SCHEMA_VERSION = 2

SCHEMA = """
CREATE TABLE IF NOT EXISTS time_blocks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    block_date TEXT NOT NULL,
    title TEXT NOT NULL,
    category TEXT NOT NULL DEFAULT 'work',
    start_time TEXT NOT NULL,
    end_time TEXT NOT NULL,
    planned_minutes INTEGER NOT NULL,
    actual_minutes INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'planned',
    notified_pre INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_time_blocks_date ON time_blocks(block_date);

CREATE TABLE IF NOT EXISTS inbox_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    content TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'unprocessed',
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS daily_logs (
    log_date TEXT PRIMARY KEY,
    is_locked INTEGER NOT NULL DEFAULT 0,
    morning_sent INTEGER NOT NULL DEFAULT 0,
    evening_sent INTEGER NOT NULL DEFAULT 0,
    card_message_id INTEGER,
    reflection_note TEXT
);

CREATE TABLE IF NOT EXISTS routine_templates (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    day_of_week INTEGER NOT NULL,
    title TEXT NOT NULL,
    category TEXT NOT NULL DEFAULT 'work',
    start_time TEXT NOT NULL,
    end_time TEXT NOT NULL,
    is_active INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS chat_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id TEXT NOT NULL,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_chat_messages_chat ON chat_messages(chat_id, id);
"""

# Seeded once (when routine_templates is empty). Day 0=Monday .. 6=Sunday.
DEFAULT_ROUTINE_TEMPLATES: list[tuple[int, str, str, str, str]] = [
    # Weekday focus blocks (Mon–Fri)
    *[
        (day, "Fokus Kerja (Blok 1)", "work", "09:00", "12:00")
        for day in range(5)
    ],
    *[
        (day, "Fokus Kerja (Blok 2)", "work", "13:30", "17:00")
        for day in range(5)
    ],
    # Evening deep work for the side project (Mon–Fri)
    *[
        (day, "Deep Work: Side Project", "deep_work", "20:00", "21:30")
        for day in range(5)
    ],
    # Weekend deep work + weekly review
    (5, "Deep Work: Side Project", "deep_work", "08:00", "11:00"),
    (6, "Weekly Review & Planning", "personal", "08:00", "10:00"),
]

_BLOCK_FIELDS = {
    "block_date",
    "title",
    "category",
    "start_time",
    "end_time",
    "planned_minutes",
    "actual_minutes",
    "status",
    "notified_pre",
}
_INBOX_FIELDS = {"content", "status"}
_DAILY_LOG_FIELDS = {
    "is_locked",
    "morning_sent",
    "evening_sent",
    "card_message_id",
    "reflection_note",
}


class Database:
    """Small synchronous SQLite helper. One short-lived connection per call."""

    def __init__(self, path: str | Path):
        self.path = Path(path)

    @contextmanager
    def connection(self) -> Iterator[sqlite3.Connection]:
        """Yield a configured connection; commit on success, rollback on error."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA busy_timeout=5000;")
            conn.execute("PRAGMA foreign_keys=ON;")
            conn.execute("PRAGMA journal_mode=WAL;")
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    @contextmanager
    def _using(self, conn: sqlite3.Connection | None) -> Iterator[sqlite3.Connection]:
        if conn is not None:
            yield conn
        else:
            with self.connection() as managed:
                yield managed

    def init_schema(self) -> None:
        """Create tables/indexes, run schema bootstrap, and record schema version."""
        with self.connection() as conn:
            current = int(conn.execute("PRAGMA user_version;").fetchone()[0])
            if current > SCHEMA_VERSION:
                raise RuntimeError(
                    f"Database schema version {current} is newer than this Tym "
                    f"build supports (max {SCHEMA_VERSION}). Upgrade Tym first."
                )
            conn.executescript(SCHEMA)
            self.seed_default_templates(conn)
            if current != SCHEMA_VERSION:
                conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION};")

    def schema_version(self) -> int:
        """Return the SQLite schema version stored in ``PRAGMA user_version``."""
        with self.connection() as conn:
            return int(conn.execute("PRAGMA user_version;").fetchone()[0])

    def seed_default_templates(self, conn: sqlite3.Connection | None = None) -> None:
        with self._using(conn) as c:
            count = c.execute("SELECT COUNT(*) AS n FROM routine_templates").fetchone()["n"]
            if count:
                return
            c.executemany(
                """
                INSERT INTO routine_templates
                    (day_of_week, title, category, start_time, end_time, is_active)
                VALUES (?, ?, ?, ?, ?, 1)
                """,
                DEFAULT_ROUTINE_TEMPLATES,
            )

    # ------------------------------------------------------------------ blocks
    def blocks_for_date(
        self,
        block_date: str,
        *,
        active_only: bool = False,
        conn: sqlite3.Connection | None = None,
    ) -> list[dict[str, Any]]:
        sql = "SELECT * FROM time_blocks WHERE block_date = ?"
        if active_only:
            sql += " AND status IN ('planned', 'locked', 'active', 'done')"
        sql += " ORDER BY start_time ASC, id ASC"
        with self._using(conn) as c:
            return [dict(row) for row in c.execute(sql, (block_date,)).fetchall()]

    def get_block(
        self, block_id: int, *, conn: sqlite3.Connection | None = None
    ) -> dict[str, Any] | None:
        with self._using(conn) as c:
            row = c.execute("SELECT * FROM time_blocks WHERE id = ?", (block_id,)).fetchone()
            return dict(row) if row else None

    def insert_block(
        self,
        *,
        block_date: str,
        title: str,
        category: str,
        start_time: str,
        end_time: str,
        planned_minutes: int,
        status: str = "planned",
        actual_minutes: int = 0,
        notified_pre: int = 0,
        conn: sqlite3.Connection | None = None,
    ) -> dict[str, Any]:
        with self._using(conn) as c:
            cursor = c.execute(
                """
                INSERT INTO time_blocks
                    (block_date, title, category, start_time, end_time,
                     planned_minutes, actual_minutes, status, notified_pre)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    block_date,
                    title,
                    category,
                    start_time,
                    end_time,
                    planned_minutes,
                    actual_minutes,
                    status,
                    notified_pre,
                ),
            )
            row = c.execute(
                "SELECT * FROM time_blocks WHERE id = ?", (cursor.lastrowid,)
            ).fetchone()
            return dict(row)

    def update_block(
        self,
        block_id: int,
        fields: dict[str, Any],
        *,
        conn: sqlite3.Connection | None = None,
    ) -> dict[str, Any] | None:
        clean = {k: v for k, v in fields.items() if k in _BLOCK_FIELDS}
        with self._using(conn) as c:
            if clean:
                assignments = ", ".join(f"{key} = ?" for key in clean)
                c.execute(
                    f"UPDATE time_blocks SET {assignments} WHERE id = ?",
                    (*clean.values(), block_id),
                )
            row = c.execute("SELECT * FROM time_blocks WHERE id = ?", (block_id,)).fetchone()
            return dict(row) if row else None

    # ------------------------------------------------------------------- inbox
    def insert_inbox_item(
        self, content: str, *, conn: sqlite3.Connection | None = None
    ) -> dict[str, Any]:
        with self._using(conn) as c:
            cursor = c.execute("INSERT INTO inbox_items (content) VALUES (?)", (content,))
            row = c.execute(
                "SELECT * FROM inbox_items WHERE id = ?", (cursor.lastrowid,)
            ).fetchone()
            return dict(row)

    def get_inbox_item(
        self, item_id: int, *, conn: sqlite3.Connection | None = None
    ) -> dict[str, Any] | None:
        with self._using(conn) as c:
            row = c.execute("SELECT * FROM inbox_items WHERE id = ?", (item_id,)).fetchone()
            return dict(row) if row else None

    def list_inbox_items(
        self, status: str = "unprocessed", *, conn: sqlite3.Connection | None = None
    ) -> list[dict[str, Any]]:
        with self._using(conn) as c:
            rows = c.execute(
                "SELECT * FROM inbox_items WHERE status = ? ORDER BY created_at ASC, id ASC",
                (status,),
            ).fetchall()
            return [dict(row) for row in rows]

    def update_inbox_item(
        self,
        item_id: int,
        fields: dict[str, Any],
        *,
        conn: sqlite3.Connection | None = None,
    ) -> dict[str, Any] | None:
        clean = {k: v for k, v in fields.items() if k in _INBOX_FIELDS}
        with self._using(conn) as c:
            if clean:
                assignments = ", ".join(f"{key} = ?" for key in clean)
                c.execute(
                    f"UPDATE inbox_items SET {assignments} WHERE id = ?",
                    (*clean.values(), item_id),
                )
            row = c.execute("SELECT * FROM inbox_items WHERE id = ?", (item_id,)).fetchone()
            return dict(row) if row else None

    def count_unprocessed_inbox(self, *, conn: sqlite3.Connection | None = None) -> int:
        with self._using(conn) as c:
            row = c.execute(
                "SELECT COUNT(*) AS n FROM inbox_items WHERE status = 'unprocessed'"
            ).fetchone()
            return int(row["n"])

    # -------------------------------------------------------------- daily logs
    def get_daily_log(
        self, log_date: str, *, conn: sqlite3.Connection | None = None
    ) -> dict[str, Any] | None:
        with self._using(conn) as c:
            row = c.execute("SELECT * FROM daily_logs WHERE log_date = ?", (log_date,)).fetchone()
            return dict(row) if row else None

    def upsert_daily_log(
        self, log_date: str, *, conn: sqlite3.Connection | None = None
    ) -> dict[str, Any]:
        with self._using(conn) as c:
            c.execute("INSERT OR IGNORE INTO daily_logs (log_date) VALUES (?)", (log_date,))
            row = c.execute("SELECT * FROM daily_logs WHERE log_date = ?", (log_date,)).fetchone()
            return dict(row)

    def update_daily_log(
        self,
        log_date: str,
        fields: dict[str, Any],
        *,
        conn: sqlite3.Connection | None = None,
    ) -> dict[str, Any]:
        clean = {k: v for k, v in fields.items() if k in _DAILY_LOG_FIELDS}
        with self._using(conn) as c:
            c.execute("INSERT OR IGNORE INTO daily_logs (log_date) VALUES (?)", (log_date,))
            if clean:
                assignments = ", ".join(f"{key} = ?" for key in clean)
                c.execute(
                    f"UPDATE daily_logs SET {assignments} WHERE log_date = ?",
                    (*clean.values(), log_date),
                )
            row = c.execute("SELECT * FROM daily_logs WHERE log_date = ?", (log_date,)).fetchone()
            return dict(row)

    # ----------------------------------------------------------- chat history
    def add_chat_message(
        self,
        chat_id: str | int,
        role: str,
        content: str,
        *,
        conn: sqlite3.Connection | None = None,
    ) -> dict[str, Any]:
        with self._using(conn) as c:
            cursor = c.execute(
                "INSERT INTO chat_messages (chat_id, role, content) VALUES (?, ?, ?)",
                (str(chat_id), role, content),
            )
            row = c.execute(
                "SELECT * FROM chat_messages WHERE id = ?", (cursor.lastrowid,)
            ).fetchone()
            return dict(row)

    def get_chat_messages(
        self,
        chat_id: str | int,
        limit: int = 12,
        *,
        conn: sqlite3.Connection | None = None,
    ) -> list[dict[str, Any]]:
        with self._using(conn) as c:
            rows = c.execute(
                """
                SELECT * FROM (
                    SELECT * FROM chat_messages
                    WHERE chat_id = ?
                    ORDER BY id DESC
                    LIMIT ?
                ) ORDER BY id ASC
                """,
                (str(chat_id), int(limit)),
            ).fetchall()
            return [dict(row) for row in rows]

    def clear_chat_history(
        self,
        chat_id: str | int,
        *,
        conn: sqlite3.Connection | None = None,
    ) -> int:
        with self._using(conn) as c:
            cursor = c.execute(
                "DELETE FROM chat_messages WHERE chat_id = ?", (str(chat_id),)
            )
            return int(cursor.rowcount)

    # ------------------------------------------------------- routine templates
    def routine_templates_for_day(
        self, day_of_week: int, *, conn: sqlite3.Connection | None = None
    ) -> list[dict[str, Any]]:
        with self._using(conn) as c:
            rows = c.execute(
                """
                SELECT * FROM routine_templates
                WHERE day_of_week = ? AND is_active = 1
                ORDER BY start_time ASC, id ASC
                """,
                (day_of_week,),
            ).fetchall()
            return [dict(row) for row in rows]
