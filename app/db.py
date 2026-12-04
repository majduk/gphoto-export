"""SQLite state store (thread-safe, single connection, WAL)."""

from __future__ import annotations

import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

SCHEMA = """
CREATE TABLE IF NOT EXISTS kv (
    key   TEXT PRIMARY KEY,
    value TEXT
);

CREATE TABLE IF NOT EXISTS exports (
    set_id         TEXT PRIMARY KEY,
    first_seen     REAL NOT NULL,
    last_part_seen REAL NOT NULL,
    status         TEXT NOT NULL DEFAULT 'pending',   -- pending | finalizing | done | error
    completed_at   REAL,
    error          TEXT
);

CREATE TABLE IF NOT EXISTS parts (
    drive_id     TEXT PRIMARY KEY,
    set_id       TEXT NOT NULL,
    name         TEXT NOT NULL,
    size         INTEGER,
    md5          TEXT,
    created_time TEXT,
    status       TEXT NOT NULL DEFAULT 'new',  -- new | downloaded | processed | error
    error        TEXT,
    updated_at   REAL
);
CREATE INDEX IF NOT EXISTS parts_set ON parts(set_id);

CREATE TABLE IF NOT EXISTS set_json (
    set_id    TEXT NOT NULL,
    dir       TEXT NOT NULL,
    json_name TEXT NOT NULL,
    kind      TEXT NOT NULL,          -- media | album
    data      TEXT NOT NULL,
    PRIMARY KEY (set_id, dir, json_name)
);

CREATE TABLE IF NOT EXISTS media (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    hash        TEXT NOT NULL UNIQUE,
    size        INTEGER NOT NULL,
    orig_name   TEXT NOT NULL,
    rel_path    TEXT NOT NULL,
    taken_ts    INTEGER,
    has_json    INTEGER NOT NULL DEFAULT 0,
    json        TEXT,
    set_id      TEXT,
    imported_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS media_alias (
    size     INTEGER NOT NULL,
    crc32    INTEGER NOT NULL,
    name     TEXT NOT NULL,
    media_id INTEGER NOT NULL REFERENCES media(id),
    PRIMARY KEY (size, crc32, name)
);

CREATE TABLE IF NOT EXISTS albums (
    media_id  INTEGER NOT NULL REFERENCES media(id),
    album     TEXT NOT NULL,
    link_path TEXT,
    PRIMARY KEY (media_id, album)
);

CREATE TABLE IF NOT EXISTS deferred (
    set_id   TEXT NOT NULL,
    dir      TEXT NOT NULL,
    name     TEXT NOT NULL,
    path     TEXT NOT NULL,
    size     INTEGER NOT NULL,
    crc32    INTEGER NOT NULL,
    PRIMARY KEY (set_id, dir, name)
);
"""


class Database:
    def __init__(self, path: Path | str):
        self.path = str(path)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._conn.executescript(SCHEMA)

    # -- low level -------------------------------------------------------
    def execute(self, sql: str, params: tuple | dict = ()) -> sqlite3.Cursor:
        with self._lock:
            return self._conn.execute(sql, params)

    def one(self, sql: str, params: tuple | dict = ()) -> sqlite3.Row | None:
        with self._lock:
            return self._conn.execute(sql, params).fetchone()

    def all(self, sql: str, params: tuple | dict = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self._conn.execute(sql, params).fetchall()

    def scalar(self, sql: str, params: tuple | dict = ()) -> Any:
        row = self.one(sql, params)
        return row[0] if row else None

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            self._conn.execute("BEGIN")
            try:
                yield self._conn
                self._conn.execute("COMMIT")
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise

    # -- kv ----------------------------------------------------------------
    def get(self, key: str, default: str | None = None) -> str | None:
        v = self.scalar("SELECT value FROM kv WHERE key=?", (key,))
        return default if v is None else v

    def set(self, key: str, value: Any) -> None:
        self.execute(
            "INSERT INTO kv(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, None if value is None else str(value)),
        )

    # -- parts / exports ---------------------------------------------------
    def upsert_part(self, drive_id: str, set_id: str, name: str, size: int | None,
                    md5: str | None, created_time: str | None) -> bool:
        """Returns True when the part is new."""
        now = time.time()
        with self.transaction() as c:
            exists = c.execute("SELECT 1 FROM parts WHERE drive_id=?", (drive_id,)).fetchone()
            if exists:
                return False
            c.execute(
                "INSERT INTO parts(drive_id, set_id, name, size, md5, created_time, status, updated_at)"
                " VALUES(?,?,?,?,?,?,'new',?)",
                (drive_id, set_id, name, size, md5, created_time, now),
            )
            c.execute(
                "INSERT INTO exports(set_id, first_seen, last_part_seen) VALUES(?,?,?)"
                " ON CONFLICT(set_id) DO UPDATE SET last_part_seen=excluded.last_part_seen,"
                " status=CASE WHEN exports.status='done' THEN 'pending' ELSE exports.status END",
                (set_id, now, now),
            )
            return True

    def set_part_status(self, drive_id: str, status: str, error: str | None = None) -> None:
        self.execute(
            "UPDATE parts SET status=?, error=?, updated_at=? WHERE drive_id=?",
            (status, error, time.time(), drive_id),
        )

    def stats(self) -> dict[str, Any]:
        return {
            "media": self.scalar("SELECT COUNT(*) FROM media") or 0,
            "media_bytes": self.scalar("SELECT COALESCE(SUM(size),0) FROM media") or 0,
            "without_json": self.scalar("SELECT COUNT(*) FROM media WHERE has_json=0") or 0,
            "albums": self.scalar("SELECT COUNT(DISTINCT album) FROM albums") or 0,
            "deferred": self.scalar("SELECT COUNT(*) FROM deferred") or 0,
            "parts_pending": self.scalar("SELECT COUNT(*) FROM parts WHERE status IN ('new','downloaded')") or 0,
            "parts_error": self.scalar("SELECT COUNT(*) FROM parts WHERE status='error'") or 0,
        }
