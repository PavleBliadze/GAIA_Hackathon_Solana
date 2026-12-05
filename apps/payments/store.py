"""Durable records, callback inbox and transactional state-change outbox."""
from __future__ import annotations

from datetime import datetime, timezone
from uuid import uuid4

from packages.contracts.db import DB, dumps, loads

SCHEMA = """
CREATE TABLE IF NOT EXISTS records (
    id TEXT PRIMARY KEY, kind TEXT NOT NULL, data TEXT NOT NULL, grant_hash TEXT
);
CREATE INDEX IF NOT EXISTS records_kind ON records(kind);
CREATE TABLE IF NOT EXISTS nonces (nonce TEXT PRIMARY KEY, record_id TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS inbox (
    id TEXT PRIMARY KEY, raw BLOB NOT NULL, content_type TEXT NOT NULL,
    received_at TEXT NOT NULL, processed INTEGER NOT NULL DEFAULT 0, result TEXT
);
CREATE TABLE IF NOT EXISTS outbox (
    id TEXT PRIMARY KEY, body TEXT NOT NULL, delivered INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def new_id(prefix: str) -> str:
    return prefix + uuid4().hex


class Store:
    def __init__(self, path):
        self.db = DB(path, SCHEMA)

    def get(self, kind: str, record_id: str) -> dict | None:
        row = self.db.one("SELECT data FROM records WHERE kind=? AND id=?", kind, record_id)
        return loads(row["data"]) if row else None

    def list(self, kind: str) -> list[dict]:
        return [loads(row["data"]) for row in self.db.all("SELECT data FROM records WHERE kind=?", kind)]

    @staticmethod
    def insert(c, kind: str, record_id: str, data: dict, grant_hash=None) -> None:
        c.execute("INSERT INTO records VALUES (?,?,?,?)", (record_id, kind, dumps(data), grant_hash))
        if kind == "refund":
            # The reservation itself is observable even if /reverse remains processing.
            Store.event(c, kind, data, verified=False)

    @staticmethod
    def event(c, kind: str, data: dict, *, verified: bool) -> None:
        event = {
            "event_id": new_id("ev_"), "kind": kind,
            "operation_id": data.get("operation_id"), "refund_id": data.get("refund_id"),
            "status": data["status"], "amount": data["amount"], "currency": data["currency"],
            "verified": verified, "provider": data.get("provider", {}), "at": now(),
        }
        if kind == "enrollment":
            event.update(enrollment_id=data["enrollment_id"], payer_id=data["payer_id"],
                         card_mask=data.get("card_mask"))
        c.execute("INSERT INTO outbox (id,body) VALUES (?,?)", (event["event_id"], dumps(event)))

    def change(self, kind: str, record_id: str, status: str | None = None, *,
               verified: bool = False, **updates) -> dict:
        with self.db.tx() as c:
            row = c.execute("SELECT data FROM records WHERE id=? AND kind=?", (record_id, kind)).fetchone()
            if row is None:
                raise KeyError(record_id)
            data = loads(row["data"])
            if kind == "enrollment" and data.get("forgotten"):
                return data
            previous = data["status"]
            # Stale callbacks/status reads cannot undo confirmed terminal outcomes.
            if kind == "operation" and previous == "PAID":
                status = "PAID"
            elif kind == "operation" and previous in {"FAILED", "CANCELED_BEFORE_DISPATCH"}:
                status = previous
            elif kind == "operation" and previous in {"DECLINED", "EXPIRED"} and status != "PAID":
                status = previous
            elif kind == "refund" and previous in {"REFUNDED", "REFUND_FAILED"}:
                status = previous
            elif kind == "enrollment" and previous == "ACTIVE":
                status = previous
            if kind == "operation" and "refunded_amount" in updates:
                updates["refunded_amount"] = max(data["refunded_amount"], updates["refunded_amount"])
            data.update(updates)
            data["updated_at"] = now()
            if status:
                data["status"] = status
            c.execute("UPDATE records SET data=? WHERE id=?", (dumps(data), record_id))
            if data["status"] != previous:
                self.event(c, kind, data, verified=verified)
            return data
