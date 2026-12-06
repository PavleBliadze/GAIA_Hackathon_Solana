"""Payment orchestration. Persist first; ambiguous dispatches are only polled."""
from __future__ import annotations

import json
import threading
import time
from functools import wraps
from typing import Literal
from urllib.parse import parse_qs, urlencode

import httpx
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from packages.contracts.config import FLITT_SANDBOX_MERCHANT_ID, public_base_url
from packages.contracts.db import dumps, loads
from packages.security import SecurityError, flitt_verify, object_hash, verify_envelope

from .flitt import FlittError, PaymentRail, SandboxRefused
from .store import Store, new_id, now

OPEN_OPS = {"AWAITING_PAYER", "PROCESSING", "UNKNOWN"}
OPEN_REFUNDS = {"REFUND_PENDING", "REFUND_UNKNOWN"}


def fail(code: str, message: str, status: int = 409):
    raise HTTPException(status, detail={"code": code, "message": message})


class Grant(BaseModel):
    model_config = ConfigDict(strict=True, extra="allow")
    aud: Literal["payments"]
    amount: int = Field(gt=0)
    currency: Literal["GEL"]
    expires_at: int
    nonce: str = Field(min_length=1, max_length=200)
    operation_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,100}$")


class PaymentGrant(Grant):
    type: Literal["payment_grant"]
    mode: Literal["saved_card", "hosted_checkout"]
    tenant_id: str = Field(min_length=1)
    payer_id: str = Field(min_length=1)
    checkout_id: str = Field(min_length=1)
    revision_hash: str = Field(min_length=1)
    merchant_id: str = Field(min_length=1)
    flitt_merchant_id: int
    description: str = Field(min_length=1)


class RefundGrant(Grant):
    type: Literal["refund_grant"]
    refund_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,100}$")
    case_id: str = Field(min_length=1)


def synchronized(method):
    @wraps(method)
    def run(self, *args, **kwargs):
        with self.lock:
            return method(self, *args, **kwargs)
    return run


def integer(value) -> int | None:
    if type(value) is int:
        return value
    if isinstance(value, str) and value.isascii() and value.isdigit():
        return int(value)
    return None


def provider_view(data: dict) -> dict:
    return {key: data.get(key) for key in (
        "order_status", "payment_id", "masked_card", "reversal_amount", "response_code",
    )}


def matches(data: dict, record: dict) -> bool:
    """Status success needs the order identity and exact monetary binding."""
    return (data.get("response_status") == "success"
            and data.get("order_id") == record.get("operation_id", record.get("enrollment_id"))
            and integer(data.get("merchant_id")) == FLITT_SANDBOX_MERCHANT_ID
            and integer(data.get("amount")) == record["amount"]
            and data.get("currency") == record["currency"])


class Payments:
    def __init__(self, store: Store, rail: PaymentRail, wall, keys: dict):
        self.store, self.rail, self.wall, self.keys = store, rail, wall, keys
        self.lock = threading.RLock()

    def grant(self, envelope: dict, kind: str) -> dict:
        try:
            payload = verify_envelope(envelope, self.keys)
            model = PaymentGrant if kind == "operation" else RefundGrant
            model.model_validate(payload)
            if "flitt_merchant_id" in payload and (
                type(payload["flitt_merchant_id"]) is not int
                or payload["flitt_merchant_id"] != FLITT_SANDBOX_MERCHANT_ID
            ):
                fail("sandbox_merchant_required", "Only the public sandbox merchant is allowed", 403)
            return payload
        except (SecurityError, TypeError, ValueError, AttributeError, ValidationError):
            fail("invalid_grant", "Grant signature or fields are invalid", 403)

    @staticmethod
    def existing_or_nonce(c, kind: str, record_id: str, payload: dict) -> dict | None:
        row = c.execute("SELECT * FROM records WHERE id=?", (record_id,)).fetchone()
        if row:
            if row["kind"] != kind or row["grant_hash"] != object_hash(payload):
                fail(f"{kind}_conflict", "Identifier already has a different grant")
            # A signed exact retry is a read, even after expiry; it cannot dispatch again.
            return loads(row["data"])
        if payload["expires_at"] <= int(time.time()):
            fail("grant_expired", "Grant has expired", 403)
        if c.execute("SELECT 1 FROM nonces WHERE nonce=?", (payload["nonce"],)).fetchone():
            fail("nonce_reused", "Grant nonce has already been consumed", 403)
        c.execute("INSERT INTO nonces VALUES (?,?)", (payload["nonce"], record_id))
        return None

    def require(self, kind: str, record_id: str) -> dict:
        record = self.store.get(kind, record_id)
        if record is None:
            fail(f"unknown_{kind}", "Record was not found", 404)
        return record

    @staticmethod
    def operation_view(record: dict) -> dict:
        fields = ("operation_id", "status", "mode", "amount", "currency", "checkout_url",
                  "payer_id", "tenant_id", "provider", "reason", "created_at", "updated_at", "refunded_amount")
        return {key: record[key] for key in fields}

    @staticmethod
    def refund_view(record: dict) -> dict:
        return {key: record[key] for key in ("refund_id", "operation_id", "status", "amount",
                                           "reversal_amount_before", "reversal_amount_after", "reason")}

    def checkout_params(self, order_id: str, amount: int, description: str, *, enrollment=False) -> dict:
        query = urlencode({"enr" if enrollment else "op": order_id})
        return {"order_id": order_id, "amount": amount, "currency": "GEL", "order_desc": description,
                "response_url": f"{public_base_url()}/pay/return?{query}",
                "server_callback_url": f"{public_base_url()}/pay/callback", "lifetime": 900}

    def consume_fault(self) -> bool:
        with self.store.db.tx() as c:
            row = c.execute("SELECT value FROM settings WHERE key='timeout_next_dispatch'").fetchone()
            c.execute("DELETE FROM settings WHERE key='timeout_next_dispatch'")
            return bool(row and row[0] == "true")

    @synchronized
    def create_operation(self, envelope: dict) -> dict:
        p = self.grant(envelope, "operation")
        oid = p["operation_id"]
        with self.store.db.tx() as c:
            existing = self.existing_or_nonce(c, "operation", oid, p)
            if existing:
                return self.operation_view(existing)
            record = {**p, "status": "PROCESSING", "checkout_url": None, "provider": {},
                      "reason": None, "created_at": now(), "updated_at": now(), "refunded_amount": 0,
                      "expires_local": time.time() + 900}
            Store.insert(c, "operation", oid, record, object_hash(p))
        # No transaction is held during network I/O. Only the inserter can dispatch.
        try:
            self.rail.guard()
        except SandboxRefused:
            return self.operation_view(self.store.change(
                "operation", oid, "FAILED", reason="production_credentials_refused"))
        try:
            claim = self.wall.post(f"/internal/operations/{oid}/claim", json={"revision_hash": p["revision_hash"]})
            answer = claim.json() if 200 <= claim.status_code < 300 else {}
            allowed = isinstance(answer, dict) and answer.get("ok") is True
            reason = answer.get("reason") if isinstance(answer, dict) else None
        except (httpx.HTTPError, ValueError):
            allowed, reason = False, "wall_claim_unavailable"
        if not allowed:
            return self.operation_view(self.store.change(
                "operation", oid, "CANCELED_BEFORE_DISPATCH", reason=reason or "claim_denied"))
        if p["mode"] == "saved_card":
            enrollment = self.enrollment_for(p["payer_id"])
            if not enrollment or enrollment["status"] != "ACTIVE" or not enrollment.get("rectoken"):
                return self.operation_view(self.store.change("operation", oid, "FAILED", reason="no_saved_card"))
        fault = self.consume_fault()
        try:
            if p["mode"] == "hosted_checkout":
                result = self.rail.checkout(**self.checkout_params(oid, p["amount"], p["description"]))
            else:
                result = self.rail.recurring(
                    order_id=oid, order_desc=p["description"], amount=p["amount"], currency="GEL",
                    rectoken=enrollment["rectoken"], server_callback_url=f"{public_base_url()}/pay/callback")
            if fault:
                raise FlittError("injected_timeout_after_dispatch")
            if p["mode"] == "hosted_checkout":
                url = result.get("checkout_url")
                if result.get("response_status") == "success" and isinstance(url, str) and url.startswith("https://"):
                    self.store.change("operation", oid, "AWAITING_PAYER", checkout_url=url,
                                      provider=provider_view(result))
                elif result.get("response_status") == "failure":
                    self.store.change("operation", oid, "FAILED", reason="checkout_rejected")
                else:
                    self.store.change("operation", oid, "UNKNOWN", reason="incomplete_provider_response")
            elif matches(result, record) and result.get("order_status") == "declined":
                self.store.change("operation", oid, "DECLINED", provider=provider_view(result))
            else:
                # Even an approved recurring response is not sufficient to attest payment.
                self.refresh_operation(oid)
        except SandboxRefused:
            self.store.change("operation", oid, "FAILED", reason="production_credentials_refused")
        except FlittError:
            self.store.change("operation", oid, "UNKNOWN", reason="dispatch_outcome_unknown")
        return self.operation_view(self.require("operation", oid))

    @synchronized
    def refresh_operation(self, oid: str) -> dict:
        record = self.require("operation", oid)
        if record["status"] in {"FAILED", "CANCELED_BEFORE_DISPATCH"}:
            return self.operation_view(record)
        try:
            data = self.rail.status(oid)
        except SandboxRefused:
            record = self.store.change("operation", oid, "FAILED", reason="production_credentials_refused")
            return self.operation_view(record)
        except FlittError:
            if record["status"] in OPEN_OPS:
                record = self.store.change("operation", oid, "UNKNOWN", reason="status_unavailable")
            return self.operation_view(record)
        status, verified = record["status"], False
        updates = {}
        if matches(data, record):
            order_status = data.get("order_status")
            actual = integer(data.get("actual_amount", data.get("amount")))
            if order_status == "approved" and actual == record["amount"]:
                status, verified = "PAID", True
            elif order_status == "declined":
                status, verified = "DECLINED", True
            elif order_status == "expired":
                status, verified = "EXPIRED", True
            elif order_status in {"created", "processing"}:
                status = "AWAITING_PAYER" if record["mode"] == "hosted_checkout" else "PROCESSING"
            elif record["status"] in OPEN_OPS:
                status = "UNKNOWN"
            updates["provider"] = provider_view(data)
            reversal = integer(data.get("reversal_amount"))
            if reversal is not None and 0 <= reversal <= record["amount"]:
                updates["refunded_amount"] = max(record["refunded_amount"], reversal)
        elif (record["mode"] == "hosted_checkout" and data.get("response_status") == "failure"
              and "order not found" in str(data.get("response_description", "")).lower()):
            # Flitt does not create a hosted order until the payer opens its URL.
            status = "AWAITING_PAYER" if record.get("checkout_url") else "UNKNOWN"
        elif record["status"] in OPEN_OPS:
            status = "UNKNOWN"
        if (status in {"AWAITING_PAYER", "PROCESSING"} and record["mode"] == "hosted_checkout"
                and time.time() >= record["expires_local"]):
            status, verified = "EXPIRED", False
        record = self.store.change("operation", oid, status, verified=verified,
                                   reason=None if verified else record.get("reason"), **updates)
        return self.operation_view(record)

    @synchronized
    def create_refund(self, envelope: dict) -> dict:
        p = self.grant(envelope, "refund")
        rid, oid = p["refund_id"], p["operation_id"]
        with self.store.db.tx() as c:
            existing = self.existing_or_nonce(c, "refund", rid, p)
            if existing:
                return self.refund_view(existing)
            row = c.execute("SELECT data FROM records WHERE kind='operation' AND id=?", (oid,)).fetchone()
            if not row:
                fail("unknown_operation", "Payment was not found", 404)
            operation = loads(row["data"])
            if operation["status"] != "PAID":
                fail("payment_not_paid", "Refund requires a confirmed payment")
            refunds = [loads(r[0]) for r in c.execute("SELECT data FROM records WHERE kind='refund'")]
            refunds = [r for r in refunds if r["operation_id"] == oid]
            # The provider's reversal amount may already include an unconfirmed local refund.
            # Reserve conservatively and serialize unresolved reversals to avoid attribution ambiguity.
            pending = sum(r["amount"] for r in refunds if r["status"] in OPEN_REFUNDS)
            refunded = max(operation["refunded_amount"], sum(r["amount"] for r in refunds if r["status"] == "REFUNDED"))
            if p["amount"] > operation["amount"] - refunded - pending:
                fail("refund_exceeds_remaining", "Refund exceeds unreserved paid amount")
            if pending:
                fail("refund_in_progress", "Resolve the existing refund before creating another")
            record = {**p, "status": "REFUND_PENDING", "reversal_amount_before": refunded,
                      "reversal_amount_after": None, "reason": None, "provider": {},
                      "created_at": now(), "updated_at": now(), "dispatch_attempted": False}
            Store.insert(c, "refund", rid, record, object_hash(p))
        # Establish a fresh baseline: earlier manual/provider reversals must not be
        # mistaken for this refund's effect. A failed preflight has sent no refund.
        try:
            before = self.rail.status(oid)
        except SandboxRefused:
            return self.refund_view(self.store.change("refund", rid, "REFUND_FAILED", reason="production_credentials_refused"))
        except FlittError:
            return self.refund_view(self.store.change("refund", rid, "REFUND_FAILED", reason="refund_preflight_unavailable"))
        baseline = integer(before.get("reversal_amount"))
        if (not matches(before, operation) or before.get("order_status") not in {"approved", "reversed"}
                or baseline is None or not refunded <= baseline <= operation["amount"]):
            return self.refund_view(self.store.change("refund", rid, "REFUND_FAILED", reason="refund_preflight_unverified"))
        self.store.change("operation", oid, refunded_amount=baseline)
        if p["amount"] > operation["amount"] - baseline:
            self.store.change("refund", rid, "REFUND_FAILED", reason="refund_exceeds_remaining")
            fail("refund_exceeds_remaining", "Refund exceeds provider-confirmed remaining amount")
        self.store.change("refund", rid, reversal_amount_before=baseline, dispatch_attempted=True)
        # The stable local refund id is persisted; it is not an undocumented Flitt parameter.
        # Never resend /reverse, even after a crash or an ambiguous response.
        try:
            result = self.rail.reverse(oid, p["amount"], f"VeriPay sandbox refund {rid}")
            refreshed = self.refresh_refund(rid)
            if refreshed["status"] != "REFUNDED":
                if result.get("reverse_status") == "declined" or result.get("response_status") == "failure":
                    self.store.change("refund", rid, "REFUND_FAILED", reason="refund_rejected")
        except SandboxRefused:
            self.store.change("refund", rid, "REFUND_FAILED", reason="production_credentials_refused")
        except FlittError:
            self.store.change("refund", rid, "REFUND_UNKNOWN", reason="refund_outcome_unknown")
        return self.refund_view(self.require("refund", rid))

    @synchronized
    def refresh_refund(self, rid: str) -> dict:
        record = self.require("refund", rid)
        if record["status"] not in OPEN_REFUNDS:
            return self.refund_view(record)
        if not record.get("dispatch_attempted"):
            # A crash before dispatch is never recovered by sending /reverse.
            return self.refund_view(record)
        operation = self.require("operation", record["operation_id"])
        try:
            data = self.rail.status(record["operation_id"])
        except SandboxRefused:
            return self.refund_view(self.store.change("refund", rid, "REFUND_FAILED", reason="production_credentials_refused"))
        except FlittError:
            return self.refund_view(self.store.change("refund", rid, "REFUND_UNKNOWN", reason="status_unavailable"))
        reversal = integer(data.get("reversal_amount"))
        target = record["reversal_amount_before"] + record["amount"]
        if (matches(data, operation) and data.get("order_status") in {"approved", "reversed"}
                and reversal is not None and target <= reversal <= operation["amount"]):
            # Update payment's cumulative amount first. A crash leaves a conservative reservation;
            # the still-pending refund will be confirmed on the next status poll.
            self.store.change("operation", operation["operation_id"],
                              refunded_amount=max(operation["refunded_amount"], reversal))
            record = self.store.change("refund", rid, "REFUNDED", verified=True,
                                       reversal_amount_after=reversal, provider=provider_view(data), reason=None)
        elif not matches(data, operation) or reversal is None:
            record = self.store.change("refund", rid, "REFUND_UNKNOWN", reason="incomplete_provider_status")
        else:
            record = self.store.change("refund", rid, "REFUND_PENDING", reversal_amount_after=reversal)
        return self.refund_view(record)

    def enrollment_for(self, payer_id: str) -> dict | None:
        records = [r for r in self.store.list("enrollment") if r["payer_id"] == payer_id and not r.get("forgotten")]
        return max(records, key=lambda r: r["created_at"]) if records else None

    def enrollment_view(self, payer_id: str) -> dict:
        record = self.enrollment_for(payer_id)
        return {"status": record["status"] if record else "NONE", "card_mask": record.get("card_mask") if record else None}

    @synchronized
    def create_enrollment(self, payer_id: str) -> dict:
        existing = self.enrollment_for(payer_id)
        if existing and existing["status"] == "PENDING":
            return {k: existing.get(k) for k in ("enrollment_id", "status", "checkout_url")}
        eid = new_id("enr_")
        record = {"enrollment_id": eid, "payer_id": payer_id, "status": "PENDING", "amount": 100,
                  "currency": "GEL", "rectoken": None, "card_mask": None, "checkout_url": None,
                  "created_at": now(), "updated_at": now(), "expires_local": time.time() + 900}
        with self.store.db.tx() as c:
            Store.insert(c, "enrollment", eid, record)
        try:
            data = self.rail.checkout(**self.checkout_params(eid, 100, "VeriPay sandbox card verification", enrollment=True),
                                      verification="Y", required_rectoken="Y")
            url = data.get("checkout_url")
            if data.get("response_status") == "success" and isinstance(url, str) and url.startswith("https://"):
                record = self.store.change("enrollment", eid, checkout_url=url)
            elif data.get("response_status") == "failure":
                record = self.store.change("enrollment", eid, "FAILED", reason="checkout_rejected")
        except SandboxRefused:
            record = self.store.change("enrollment", eid, "FAILED", reason="production_credentials_refused")
        except FlittError:
            pass  # Already durable PENDING; only status checks can recover it.
        return {k: record.get(k) for k in ("enrollment_id", "status", "checkout_url")}

    @synchronized
    def refresh_enrollment(self, eid: str) -> dict:
        record = self.require("enrollment", eid)
        if record.get("forgotten") or record["status"] != "PENDING":
            return record
        try:
            data = self.rail.status(eid)
        except SandboxRefused:
            return self.store.change("enrollment", eid, "FAILED", reason="production_credentials_refused")
        except FlittError:
            return record
        token = data.get("rectoken")
        # Verification charges may already be auto-reversed when we first poll them.
        if (matches(data, record) and data.get("order_status") in {"approved", "reversed"}
                and isinstance(token, str) and token):
            return self.store.change("enrollment", eid, "ACTIVE", verified=True,
                                      rectoken=token, card_mask=data.get("masked_card"), provider=provider_view(data))
        if ((matches(data, record) and data.get("order_status") in {"declined", "expired"})
                or time.time() >= record["expires_local"]):
            return self.store.change("enrollment", eid, "FAILED", reason="verification_failed_or_expired")
        return record

    @synchronized
    def forget_enrollment(self, payer_id: str) -> None:
        # Keep tombstones so a late callback can never restore a forgotten card.
        with self.store.db.tx() as c:
            for row in c.execute("SELECT id,data FROM records WHERE kind='enrollment'").fetchall():
                data = loads(row["data"])
                if data["payer_id"] == payer_id:
                    data.update(rectoken=None, card_mask=None, forgotten=True, status="FAILED")
                    c.execute("UPDATE records SET data=? WHERE id=?", (dumps(data), row["id"]))

    def receive_callback(self, raw: bytes, content_type: str) -> str:
        iid = new_id("in_")
        self.store.db.exec("INSERT INTO inbox (id,raw,content_type,received_at) VALUES (?,?,?,?)",
                           iid, raw, content_type, now())
        return iid

    @synchronized
    def process_callback(self, iid: str) -> None:
        row = self.store.db.one("SELECT * FROM inbox WHERE id=? AND processed=0", iid)
        if not row:
            return
        outcome = "invalid_body"
        try:
            if "json" in row["content_type"]:
                data = json.loads(row["raw"])
                if isinstance(data, dict) and "response" in data:
                    data = data["response"]
            else:
                values = parse_qs(row["raw"].decode("utf-8"), keep_blank_values=True)
                data = {k: v[0] for k, v in values.items() if len(v) == 1}
            if isinstance(data, dict):
                outcome = "bad_signature"
                if flitt_verify("test", data):
                    oid = data.get("order_id")
                    outcome = "unmatched_order"
                    if isinstance(oid, str):
                        op = self.store.get("operation", oid)
                        enrollment = self.store.get("enrollment", oid)
                        record = op or enrollment
                        # Callback response_status is not authority; identity/money is mandatory.
                        if record and matches({**data, "response_status": "success"}, record):
                            if op:
                                self.refresh_operation(oid)
                                for refund in self.store.list("refund"):
                                    if refund["operation_id"] == oid and refund["status"] in OPEN_REFUNDS:
                                        self.refresh_refund(refund["refund_id"])
                            else:
                                self.refresh_enrollment(oid)
                            outcome = "status_checked"
        except (ValueError, TypeError, UnicodeError):
            pass
        self.store.db.exec("UPDATE inbox SET processed=1,result=? WHERE id=?", outcome, iid)

    def deliver_outbox(self) -> None:
        for row in self.store.db.all("SELECT * FROM outbox WHERE delivered=0 ORDER BY rowid LIMIT 100"):
            try:
                response = self.wall.post("/internal/payment-events", json=loads(row["body"]))
                if 200 <= response.status_code < 300:
                    self.store.db.exec("UPDATE outbox SET delivered=1 WHERE id=?", row["id"])
                else:
                    break  # Preserve transition order while the Wall is unavailable.
            except httpx.HTTPError:
                break

    @synchronized
    def reconcile(self) -> None:
        for row in self.store.db.all("SELECT id FROM inbox WHERE processed=0 ORDER BY rowid LIMIT 100"):
            self.process_callback(row["id"])
        for record in self.store.list("operation"):
            if record["status"] in OPEN_OPS:
                self.refresh_operation(record["operation_id"])
        for record in self.store.list("refund"):
            if record["status"] in OPEN_REFUNDS:
                self.refresh_refund(record["refund_id"])
        for record in self.store.list("enrollment"):
            if record["status"] == "PENDING" and not record.get("forgotten"):
                self.refresh_enrollment(record["enrollment_id"])
        self.deliver_outbox()

    @synchronized
    def reset(self, force: bool) -> None:
        with self.store.db.tx() as c:
            records = c.execute("SELECT kind,data FROM records").fetchall()
            if not force and any((r["kind"] == "operation" and loads(r["data"])["status"] in OPEN_OPS)
                                 or (r["kind"] == "refund" and loads(r["data"])["status"] in OPEN_REFUNDS)
                                 for r in records):
                fail("unresolved_operations", "Unresolved payments or refunds require force")
            for table in ("records", "nonces", "inbox", "outbox", "settings"):
                c.execute(f"DELETE FROM {table}")
