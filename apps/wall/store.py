"""Wall persistence: mandates, proposals, operations, ledger, audit, outbox. Only the Wall writes these."""
from __future__ import annotations

import hashlib
import json
import secrets
import time
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from packages.contracts.config import FIXTURES, ROOT, SECRETS, db_path
from packages.contracts.db import DB, dumps, loads
from apps.wall import vault
from packages.security.privacy import project

TBILISI = ZoneInfo("Asia/Tbilisi")

SCHEMA = """
CREATE TABLE IF NOT EXISTS users(
  user_id TEXT PRIMARY KEY, tenant_id TEXT, role TEXT NOT NULL, name_ka TEXT, name_en TEXT, pw_hash TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS invites(
  token_hash TEXT PRIMARY KEY, user_id TEXT NOT NULL, created_at INTEGER, used_at INTEGER);
CREATE TABLE IF NOT EXISTS mandates(
  tenant_id TEXT PRIMARY KEY, persona TEXT, doc TEXT NOT NULL, version INTEGER NOT NULL DEFAULT 1,
  paused INTEGER NOT NULL DEFAULT 0, updated_at INTEGER);
CREATE TABLE IF NOT EXISTS proposals(
  proposal_id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, status TEXT NOT NULL, decision TEXT,
  shopper_words TEXT, agent_note TEXT,
  primary_doc TEXT NOT NULL,          -- {checkout_id, quote(envelope), revision_hash}
  alternatives TEXT NOT NULL,         -- [{checkout_id, quote, revision_hash, eligible, notes}]
  active_index INTEGER NOT NULL DEFAULT -1,   -- -1 = primary, else index into alternatives
  checks TEXT, reasons TEXT, risk TEXT,
  authority_hash TEXT, shopper_confirmed TEXT, payer_approved TEXT, suggested INTEGER DEFAULT 0,
  operation_id TEXT, order_id TEXT, return_case TEXT,
  expires_at INTEGER, created_at INTEGER, updated_at INTEGER);
CREATE TABLE IF NOT EXISTS operations(
  operation_id TEXT PRIMARY KEY, proposal_id TEXT, tenant_id TEXT NOT NULL, kind TEXT NOT NULL,
  mode TEXT, amount INTEGER NOT NULL, status TEXT NOT NULL, decision TEXT, revision_hash TEXT,
  grant_doc TEXT, claimed INTEGER DEFAULT 0, checkout_url TEXT, provider TEXT, reason TEXT,
  period_key TEXT, day_key TEXT, created_at INTEGER, updated_at INTEGER);
CREATE TABLE IF NOT EXISTS ledger(
  id INTEGER PRIMARY KEY AUTOINCREMENT, tenant_id TEXT NOT NULL, operation_id TEXT NOT NULL,
  entry TEXT NOT NULL,   -- reserve | release | capture | refund_credit
  amount INTEGER NOT NULL, auto INTEGER NOT NULL, period_key TEXT NOT NULL, day_key TEXT NOT NULL,
  at INTEGER NOT NULL, UNIQUE(operation_id, entry));
CREATE TABLE IF NOT EXISTS standing_usage(
  id INTEGER PRIMARY KEY AUTOINCREMENT, tenant_id TEXT, entry_id TEXT, operation_id TEXT, at INTEGER,
  released INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS returns(
  case_id TEXT PRIMARY KEY, proposal_id TEXT, tenant_id TEXT, status TEXT, amount INTEGER,
  authorization TEXT, refund_id TEXT, reason_code TEXT, shopper_words TEXT, created_at INTEGER, updated_at INTEGER);
CREATE TABLE IF NOT EXISTS outbox(
  id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT, ref TEXT, payload TEXT, status TEXT DEFAULT 'pending',
  attempts INTEGER DEFAULT 0, last_error TEXT, created_at INTEGER);
CREATE TABLE IF NOT EXISTS events_seen(event_id TEXT PRIMARY KEY, at INTEGER);
CREATE TABLE IF NOT EXISTS nonces(nonce TEXT PRIMARY KEY, at INTEGER);
CREATE TABLE IF NOT EXISTS notifications(
  id INTEGER PRIMARY KEY AUTOINCREMENT, user_id TEXT, tenant_id TEXT, kind TEXT, text_ka TEXT, text_en TEXT,
  link TEXT, read INTEGER DEFAULT 0, at INTEGER);
CREATE TABLE IF NOT EXISTS audit(
  id INTEGER PRIMARY KEY AUTOINCREMENT, at INTEGER, tenant_id TEXT, actor TEXT, kind TEXT, subject TEXT,
  outcome TEXT, detail TEXT);
CREATE TABLE IF NOT EXISTS lab_state(k TEXT PRIMARY KEY, v TEXT);
"""

db = DB(db_path("wall"), SCHEMA)


def now() -> int:
    return int(time.time())


def new_id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_hex(6)}"


def tbilisi_now() -> datetime:
    return datetime.now(TBILISI)


def period_key(persona_period: str, at: datetime | None = None) -> str:
    at = at or tbilisi_now()
    if persona_period == "week":
        y, w, _ = at.isocalendar()
        return f"{y}-W{w:02d}"
    return at.strftime("%Y-%m")


def day_key(at: datetime | None = None) -> str:
    return (at or tbilisi_now()).strftime("%Y-%m-%d")


def pw_hash(pw: str, salt: str) -> str:
    return salt + "$" + hashlib.pbkdf2_hmac("sha256", pw.encode(), salt.encode(), 120_000).hex()


def pw_check(pw: str, stored: str) -> bool:
    salt = stored.split("$", 1)[0]
    return secrets.compare_digest(pw_hash(pw, salt), stored)


# ------------------------------------------------------------------ audit

def audit(kind: str, *, tenant_id: str | None = None, actor: str = "wall", subject: str | None = None,
          outcome: str | None = None, detail: dict | None = None) -> None:
    db.exec("INSERT INTO audit(at,tenant_id,actor,kind,subject,outcome,detail) VALUES(?,?,?,?,?,?,?)",
            now(), tenant_id, actor, kind, subject, outcome, dumps(project(detail or {})))


def notify(user_id: str, tenant_id: str, kind: str, text_ka: str, text_en: str, link: str | None = None) -> None:
    db.exec("INSERT INTO notifications(user_id,tenant_id,kind,text_ka,text_en,link,at) VALUES(?,?,?,?,?,?,?)",
            user_id, tenant_id, kind, text_ka, text_en, link, now())


# ------------------------------------------------------------------ mandates

def mandate(tenant_id: str) -> dict | None:
    r = db.one("SELECT * FROM mandates WHERE tenant_id=?", tenant_id)
    if not r:
        return None
    d = vault.open_doc(r["doc"], tenant_id)
    d["paused"] = bool(r["paused"])
    d["mandate_version"] = r["version"]
    return d


def save_mandate(tenant_id: str, doc: dict) -> None:
    doc = {k: v for k, v in doc.items() if k not in ("paused", "mandate_version")}
    db.exec("UPDATE mandates SET doc=?, version=version+1, updated_at=? WHERE tenant_id=?", vault.seal(doc, tenant_id), now(), tenant_id)


def set_paused(tenant_id: str, paused: bool) -> None:
    db.exec("UPDATE mandates SET paused=?, version=version+1, updated_at=? WHERE tenant_id=?", int(paused), now(), tenant_id)


def trusted_skus() -> dict:
    return json.loads((FIXTURES / "catalogs" / "trusted_skus.json").read_text(encoding="utf-8"))


def merchant_kids() -> dict:
    return json.loads((SECRETS / "public" / "merchant_kids.json").read_text(encoding="utf-8"))


# ------------------------------------------------------------------ budget usage (from the ledger)

def spent(tenant_id: str, pkey: str) -> int:
    """Committed spend in a period: reserves − releases − verified refunds (credited to their original period)."""
    r = db.one("""SELECT COALESCE(SUM(CASE entry WHEN 'reserve' THEN amount WHEN 'release' THEN -amount
                  WHEN 'refund_credit' THEN -amount ELSE 0 END),0) AS s FROM ledger WHERE tenant_id=? AND period_key=?""",
               tenant_id, pkey)
    return int(r["s"])


def auto_spent_today(tenant_id: str, dkey: str) -> int:
    """AUTO allowance usage: reserves − releases (refunds do NOT restore AUTO allowance)."""
    r = db.one("""SELECT COALESCE(SUM(CASE entry WHEN 'reserve' THEN amount WHEN 'release' THEN -amount ELSE 0 END),0) AS s
                  FROM ledger WHERE tenant_id=? AND day_key=? AND auto=1""", tenant_id, dkey)
    return int(r["s"])


def standing_last_use(tenant_id: str, entry_id: str) -> int | None:
    r = db.one("SELECT MAX(at) AS t FROM standing_usage WHERE tenant_id=? AND entry_id=? AND released=0", tenant_id, entry_id)
    return r["t"] if r and r["t"] else None


# ------------------------------------------------------------------ seed

def seed() -> None:
    """Load personas + generated passwords. Idempotent: wipes and recreates Wall state."""
    db.reset()
    personas = json.loads((FIXTURES / "personas" / "personas.json").read_text(encoding="utf-8"))
    accounts = json.loads((SECRETS / "accounts.json").read_text(encoding="utf-8"))
    with db.tx() as c:
        for t in personas["tenants"]:
            c.execute("INSERT INTO mandates(tenant_id,persona,doc,version,paused,updated_at) VALUES(?,?,?,?,?,?)",
                      (t["tenant_id"], t["persona"], vault.seal(t, t["tenant_id"]), 1, 0, now()))
            for role in ("shopper", "payer"):
                u = t[role]
                c.execute("INSERT INTO users VALUES(?,?,?,?,?,?)",
                          (u["user_id"], t["tenant_id"], role, u["name_ka"], u["name_en"],
                           pw_hash(accounts[u["user_id"]], secrets.token_hex(8))))
        c.execute("INSERT INTO users VALUES(?,?,?,?,?,?)",
                  ("lab", None, "operator", "ლაბორატორია", "Lab operator", pw_hash(accounts["lab"], secrets.token_hex(8))))
    audit("seed", detail={"tenants": [t["tenant_id"] for t in personas["tenants"]]}, outcome="ok")
    ensure_observer()


def ensure_observer() -> None:
    db.exec("INSERT OR IGNORE INTO lab_state(k,v) VALUES('audit_epoch',?)", secrets.token_hex(12))
    if not db.one("SELECT 1 FROM users WHERE user_id='security'"):
        accounts = json.loads((SECRETS / "accounts.json").read_text(encoding="utf-8"))
        db.exec("INSERT INTO users VALUES(?,?,?,?,?,?)", "security", None, "observer", "უსაფრთხოება", "Security observer",
                pw_hash(accounts["security"], secrets.token_hex(8)))
