"""Tiny SQLite helper. One database file per service (data/<service>.db): no service reads another's DB.

`tx()` opens a write transaction with BEGIN IMMEDIATE so check-then-write sequences
(budget reservation, idempotency, single-use grants) are atomic across threads/processes.
"""
from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator


class DB:
    def __init__(self, path: Path | str, schema: str):
        self.path = str(path)
        self.schema = schema
        self._local = threading.local()
        self.init()

    def _conn(self) -> sqlite3.Connection:
        c = getattr(self._local, "conn", None)
        if c is None:
            c = sqlite3.connect(self.path, timeout=30, isolation_level=None, check_same_thread=False)
            c.row_factory = sqlite3.Row
            c.execute("PRAGMA journal_mode=WAL")
            c.execute("PRAGMA foreign_keys=ON")
            c.execute("PRAGMA busy_timeout=30000")
            self._local.conn = c
        return c

    def init(self) -> None:
        self._conn().executescript(self.schema)

    def reset(self) -> None:
        c = self._conn()
        tables = [r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
        c.execute("PRAGMA foreign_keys=OFF")
        for t in tables:
            c.execute(f'DROP TABLE IF EXISTS "{t}"')
        c.execute("PRAGMA foreign_keys=ON")
        self.init()

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        c = self._conn()
        c.execute("BEGIN IMMEDIATE")
        try:
            yield c
            c.execute("COMMIT")
        except BaseException:
            c.execute("ROLLBACK")
            raise

    def one(self, sql: str, *args: Any) -> dict | None:
        r = self._conn().execute(sql, args).fetchone()
        return dict(r) if r else None

    def all(self, sql: str, *args: Any) -> list[dict]:
        return [dict(r) for r in self._conn().execute(sql, args).fetchall()]

    def exec(self, sql: str, *args: Any) -> sqlite3.Cursor:
        return self._conn().execute(sql, args)


def dumps(o: Any) -> str:
    return json.dumps(o, ensure_ascii=False, sort_keys=True)


def loads(s: str | None) -> Any:
    return json.loads(s) if s else None
