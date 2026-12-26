"""SQLite storage under %LOCALAPPDATA%/Auren."""
from __future__ import annotations

import sqlite3
import threading
from pathlib import Path
from typing import Any, Iterable

SCHEMA = """
CREATE TABLE IF NOT EXISTS tasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    description TEXT NOT NULL,
    goal TEXT DEFAULT '',
    status TEXT DEFAULT 'pending',
    summary TEXT DEFAULT '',
    result TEXT DEFAULT '',
    steps_total INTEGER DEFAULT 0,
    steps_done INTEGER DEFAULT 0,
    created_at TEXT NOT NULL,
    finished_at TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS steps (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id INTEGER NOT NULL,
    step_no INTEGER NOT NULL,
    action_type TEXT DEFAULT '',
    description TEXT DEFAULT '',
    risk TEXT DEFAULT 'green',
    success INTEGER DEFAULT 0,
    verified INTEGER DEFAULT 1,
    summary TEXT DEFAULT '',
    created_at TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS approvals (
    id TEXT PRIMARY KEY,
    task_id INTEGER,
    risk TEXT DEFAULT '',
    title TEXT DEFAULT '',
    recipient TEXT DEFAULT '',
    destination TEXT DEFAULT '',
    content TEXT DEFAULT '',
    consequences TEXT DEFAULT '',
    signature TEXT DEFAULT '',
    status TEXT DEFAULT 'pending',
    created_at REAL DEFAULT 0,
    expires_at REAL DEFAULT 0,
    decided_at REAL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_steps_task ON steps(task_id);
CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks(status);
"""


class Database:
    def __init__(self, db_path: str | Path) -> None:
        self.path = Path(db_path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.path), check_same_thread=False, timeout=10)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA foreign_keys=ON")
            self._conn.executescript(SCHEMA)
            self._conn.commit()

    def execute(self, sql: str, params: Iterable[Any] = ()) -> sqlite3.Cursor:
        with self._lock:
            cur = self._conn.execute(sql, tuple(params))
            self._conn.commit()
            return cur

    def query(self, sql: str, params: Iterable[Any] = ()) -> list[dict[str, Any]]:
        with self._lock:
            cur = self._conn.execute(sql, tuple(params))
            return [dict(row) for row in cur.fetchall()]

    def query_one(self, sql: str, params: Iterable[Any] = ()) -> dict[str, Any] | None:
        rows = self.query(sql, params)
        return rows[0] if rows else None

    def close(self) -> None:
        with self._lock:
            try:
                self._conn.commit()
                self._conn.close()
            except Exception:
                pass
