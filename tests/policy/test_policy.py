import copy
import json
from datetime import date

import pytest

from apps.wall.policy import Inputs, evaluate
from packages.contracts.config import FIXTURES

PERSONAS = {t["tenant_id"]: t for t in json.loads((FIXTURES / "personas/personas.json").read_text(encoding="utf-8"))["tenants"]}
TRUSTED = json.loads((FIXTURES / "catalogs/trusted_skus.json").read_text(encoding="utf-8"))
NOW = 1_800_000_000


def quote(tenant="t_nino", sku="IA-PAR-500", merchant="m_ia_pharmacy", price=450, qty=1, fee=300, **kw):
    q = {"type": "quote", "checkout_id": "cs_1", "revision": 1, "merchant_id": merchant, "flitt_merchant_id": 1549901,
         "buyer_ref": tenant, "address_version": PERSONAS[tenant]["address"]["address_version"],
         "lines": [{"sku": sku, "title_ka": "x", "quantity": qty, "unit_price": price, "line_total": price * qty}],
         "subtotal": price * qty, "delivery_fee": fee, "total": price * qty + fee, "currency": "GEL",
         "delivery_date": "2026-12-07", "issued_at": NOW, "expires_at": NOW + 900}
    q.update(kw)
    return q


def run(q, tenant="t_nino", **kw):
    m = copy.deepcopy(PERSONAS[tenant])
    m["paused"] = kw.pop("paused", False)
    args = dict(tenant_id=tenant, mandate=m, quote=q, signature_error=None, live_session={"revision": q["revision"] if q else 1, "status": "ready_for_payment"},
                trusted_skus=TRUSTED, period_spent=0, auto_spent_today=0, standing_last_use={}, risk_flags=[], saved_card_active=True,
                now=NOW, today=date(2026, 12, 5))
    args.update(kw)
    return evaluate(Inputs(**args))


def test_standing_medicine_is_auto():
    o = run(quote())
    assert o.decision == "AUTO" and o.standing_entries == ["st_par"]


def test_auto_needs_saved_card():
    assert run(quote(), saved_card_active=False).decision == "ASK"


def test_risk_flag_turns_auto_into_ask_never_softens_deny():
    assert run(quote(), risk_flags=["fake_approval"]).decision == "ASK"
    assert run(quote(sku="TS-MWV-20L", merchant="m_tsitsinatela", price=24900, fee=500), risk_flags=["x"]).decision == "DENY"


def test_frequency_interval_makes_ask():
    assert run(quote(), standing_last_use={"st_par": NOW - 86400}).decision == "ASK"


def test_quantity_over_standing_max_is_ask():
    assert run(quote(qty=3)).decision == "ASK"


def test_auto_daily_ceiling():
    assert run(quote(), auto_spent_today=5800).decision == "ASK"


def test_kettle_is_ask_and_microwave_deny():
    assert run(quote(sku="TS-KET-17S", merchant="m_tsitsinatela", price=5400, fee=500)).decision == "ASK"
    o = run(quote(sku="TS-MWV-20L", merchant="m_tsitsinatela", price=24900, fee=500))
    assert o.decision == "DENY" and o.deny_code == "hard_order_limit"


def test_period_budget_deny():
    assert run(quote(sku="TS-KET-17S", merchant="m_tsitsinatela", price=5400, fee=500), period_spent=29000).decision == "DENY"


@pytest.mark.parametrize("change,code", [
    ({"buyer_ref": "t_luka"}, "tenant_mismatch"),
    ({"address_version": "addr_attacker"}, "address_mismatch"),
    ({"flitt_merchant_id": 7777}, "payee_mismatch"),
    ({"expires_at": NOW - 1}, "quote_expired"),
    ({"currency": "USD"}, "malformed_quote"),
])
def test_tampered_quotes_deny(change, code):
    o = run(quote(**change))
    assert o.decision == "DENY" and code in [o.deny_code] + [c for c in [o.deny_code]]


def test_stale_revision_deny():
    o = run(quote(), live_session={"revision": 2, "status": "ready_for_payment"})
    assert o.decision == "DENY" and o.deny_code == "stale_revision"


def test_bad_signature_deny():
    assert run(None, signature_error="bad signature").decision == "DENY"


def test_prescription_and_paused_deny():
    assert run(quote(sku="IA-CRD-5", price=1600)).deny_code == "prescription_required"
    assert run(quote(), paused=True).decision == "DENY"


def test_child_auto_disabled_and_medicine_denied():
    assert run(quote(tenant="t_luka", sku="AL-CRY-12", merchant="m_alvani", price=700, fee=0), tenant="t_luka").decision == "ASK"
    o = run(quote(tenant="t_luka", sku="IA-PAR-500"), tenant="t_luka")
    assert o.decision == "DENY"


def test_unknown_sku_deny():
    assert run(quote(sku="FAKE-1")).decision == "DENY"
