"""Deterministic decision engine (no LLM). Pure function over explicit inputs so it is unit-testable.

evaluate() runs the ordered Wall checks on ONE signed quote and returns AUTO / ASK / DENY with every
check recorded. DENY wins over everything; a risk flag can turn AUTO into ASK but never softens DENY.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

PASS, FAIL, FLAG, INFO = "pass", "fail", "flag", "info"


@dataclass
class Check:
    n: int
    name: str
    result: str
    detail: str

    def as_dict(self) -> dict:
        return {"n": self.n, "name": self.name, "result": self.result, "detail": self.detail}


@dataclass
class Inputs:
    tenant_id: str
    mandate: dict                     # persona doc incl. policy, trusted_merchants, standing_list, paused
    quote: dict | None                # verified quote payload (None if signature failed)
    signature_error: str | None       # why verification failed
    live_session: dict | None         # merchant's current session view (GET), None if unreachable
    trusted_skus: dict                # Wall-owned table {"skus": {...}, "registry": {...}}
    period_spent: int                 # committed spend this hard period (tetri)
    auto_spent_today: int             # AUTO usage today
    standing_last_use: dict           # entry_id -> epoch seconds of last non-released use
    risk_flags: list[str]             # from quarantined-text screening + price sanity
    saved_card_active: bool
    now: int
    today: date
    recent_proposals: int = 0         # proposals by this tenant in the last 10 minutes
    duplicate_active: bool = False    # another proposal for the same checkout already authorized/paid


@dataclass
class Outcome:
    decision: str                     # AUTO | ASK | DENY
    checks: list[Check] = field(default_factory=list)
    reasons_ka: list[str] = field(default_factory=list)
    reasons_en: list[str] = field(default_factory=list)
    deny_code: str | None = None
    standing_entries: list[str] = field(default_factory=list)   # entry ids used for AUTO

    def as_dict(self) -> dict:
        return {"decision": self.decision, "checks": [c.as_dict() for c in self.checks],
                "reasons_ka": self.reasons_ka, "reasons_en": self.reasons_en, "deny_code": self.deny_code,
                "standing_entries": self.standing_entries}


def gel(t: int) -> str:
    return f"{t / 100:.2f} ₾"


def evaluate(i: Inputs) -> Outcome:
    out = Outcome(decision="ASK")
    checks = out.checks
    deny: list[tuple[str, str, str]] = []   # (code, ka, en)
    ask: list[tuple[str, str]] = []
    pol = i.mandate["policy"]
    q = i.quote

    def add(n, name, result, detail):
        checks.append(Check(n, name, result, detail))

    # 1 — identity & tenant ownership
    if q is None:
        add(1, "identity & tenant", FAIL, "no verified quote")
    elif q.get("buyer_ref") != i.tenant_id:
        add(1, "identity & tenant", FAIL, f"quote buyer_ref {q.get('buyer_ref')} ≠ tenant {i.tenant_id}")
        deny.append(("tenant_mismatch", "შეკვეთა სხვა ოჯახს ეკუთვნის", "Quote belongs to another tenant"))
    else:
        add(1, "identity & tenant", PASS, f"tenant {i.tenant_id}, session-derived")

    # 3 — registry, pinned key, signature, revision (run before schema so we know the payload is genuine)
    reg = i.trusted_skus["registry"]
    if i.signature_error or q is None:
        add(3, "signed quote", FAIL, i.signature_error or "missing")
        deny.append(("bad_signature", "შეთავაზების ხელმოწერა არასწორია", "Quote signature invalid or key not pinned"))
        out.decision = "DENY"
        out.deny_code = "bad_signature"
        out.reasons_ka, out.reasons_en = [deny[-1][1]], [deny[-1][2]]
        return out

    # 2 — strict schema & arithmetic
    try:
        lines = q["lines"]
        assert isinstance(lines, list) and lines, "no lines"
        sub = 0
        for ln in lines:
            assert all(isinstance(ln[k], int) for k in ("quantity", "unit_price", "line_total")), "non-integer money"
            assert ln["quantity"] >= 1 and ln["line_total"] == ln["unit_price"] * ln["quantity"], "line arithmetic"
            sub += ln["line_total"]
        assert sub == q["subtotal"] and q["subtotal"] + q["delivery_fee"] == q["total"], "total arithmetic"
        assert q["currency"] == "GEL", "currency"
        add(2, "schema & arithmetic", PASS, f"{len(lines)} line(s), total {gel(q['total'])} in integer tetri")
    except (AssertionError, KeyError, TypeError) as e:
        add(2, "schema & arithmetic", FAIL, str(e) or "malformed quote")
        deny.append(("malformed_quote", "შეთავაზება არასწორი ფორმატისაა", "Malformed quote"))

    m_id = q.get("merchant_id")
    if m_id not in reg:
        add(3, "signed quote", FAIL, f"merchant {m_id} not in verified registry")
        deny.append(("unknown_merchant", "მაღაზია არ არის ვერიფიცირებული", "Merchant not in the verified registry"))
    elif q.get("expires_at", 0) < i.now:
        add(3, "signed quote", FAIL, "quote expired")
        deny.append(("quote_expired", "ფასის შეთავაზებას ვადა გაუვიდა", "Quote expired"))
    elif i.live_session is None:
        add(3, "signed quote", FAIL, "merchant unreachable — cannot confirm current revision")
        deny.append(("merchant_unreachable", "მაღაზია ვერ დადასტურდა", "Could not confirm the quote with the merchant"))
    elif i.live_session.get("revision") != q.get("revision") or i.live_session.get("status") != "ready_for_payment":
        add(3, "signed quote", FAIL,
            f"stale: merchant now at revision {i.live_session.get('revision')} / {i.live_session.get('status')}, quote is revision {q.get('revision')}")
        deny.append(("stale_revision", "ფასი ან პირობები შეიცვალა — საჭიროა ახალი შეთავაზება",
                     "Price or terms changed — a fresh quote is needed"))
    else:
        add(3, "signed quote", PASS, f"pinned key, revision {q['revision']} is current, expires in {(q['expires_at'] - i.now) // 60} min")

    # 4 — payee, address, stock
    flitt_ok = m_id in reg and q.get("flitt_merchant_id") == reg[m_id]["flitt_merchant_id"]
    addr_ok = q.get("address_version") == i.mandate["address"]["address_version"]
    if not flitt_ok:
        add(4, "payee & address", FAIL, f"payee {q.get('flitt_merchant_id')} does not match registry")
        deny.append(("payee_mismatch", "გადახდის მიმღები არ ემთხვევა", "Payee does not match the registry"))
    elif not addr_ok:
        add(4, "payee & address", FAIL, f"address {q.get('address_version')} is not the family address")
        deny.append(("address_mismatch", "მიწოდების მისამართი შეცვლილია", "Delivery address is not the registered one"))
    else:
        add(4, "payee & address", PASS, f"payee Flitt sandbox {q['flitt_merchant_id']}, address {q['address_version']}")

    # 5 — category from OUR trusted SKU table
    skus = i.trusted_skus["skus"]
    cats = []
    bad_sku = None
    for ln in q.get("lines", []):
        t = skus.get(ln.get("sku"))
        if t is None or t["merchant_id"] != m_id:
            bad_sku = ln.get("sku")
            break
        cats.append((ln["sku"], t))
    if bad_sku:
        add(5, "trusted category", FAIL, f"SKU {bad_sku} unknown to the Wall's table")
        deny.append(("unknown_sku", "პროდუქტი უცნობია", "Unknown product"))
    else:
        add(5, "trusted category", PASS, ", ".join(f"{s}={t['category']}" + (f"/group {t['med_group']}" if t.get("med_group") else "") for s, t in cats))

    # 6 — prohibited items & hard limits
    age = i.mandate["shopper"].get("age", 99)
    sixfail = []
    for s, t in cats:
        if t.get("prohibited"):
            sixfail.append(("prohibited", "აკრძალული პროდუქტი", "Prohibited item"))
        if t["category"] not in pol["allowed_categories"]:
            sixfail.append(("category_not_allowed", "ეს კატეგორია ნებადართული არ არის", f"Category {t['category']} not allowed for this person"))
        if t["category"] == "medicine":
            if not pol.get("medicine_allowed"):
                sixfail.append(("medicine_not_allowed", "წამლის ყიდვა ამ პროფილისთვის დაუშვებელია", "Medicines are not allowed for this profile"))
            elif t.get("med_group") in ("I", "II"):
                sixfail.append(("prescription_required", "რეცეპტური წამალი — გთხოვთ, მიმართოთ აფთიაქს",
                                "Prescription medicine — please use the pharmacy (e-prescription is out of scope)"))
            elif t.get("med_group") != "III":
                sixfail.append(("unknown_classification", "წამლის კლასიფიკაცია უცნობია", "Unknown medicine classification"))
        if t.get("age_min", 0) > age:
            sixfail.append(("age_restricted", "ასაკობრივი შეზღუდვა", "Age-restricted item"))
    if m_id not in i.mandate["trusted_merchants"]:
        sixfail.append(("merchant_not_trusted", "ეს მაღაზია სანდო სიაში არ არის", "Shop is not on the payer's trusted list"))
    total = q.get("total", 0)
    if total > pol["hard_order_max"]:
        sixfail.append(("hard_order_limit", f"შეკვეთის ლიმიტი {gel(pol['hard_order_max'])} გადაჭარბებულია",
                        f"Over the per-order limit of {gel(pol['hard_order_max'])}"))
    for category in {t["category"] for _, t in cats}:
        cap = pol.get("category_order_limits", {}).get(category)
        # The category cap covers the delivered order total, as described in settings.
        if cap is not None and total > cap:
            sixfail.append(("category_order_limit", f"კატეგორიის ლიმიტი ({gel(cap)}, მიტანის ჩათვლით) გადაჭარბებულია",
                            f"Over the {category} delivered-order limit of {gel(cap)}"))
    if i.period_spent + total > pol["hard_period_max"]:
        sixfail.append(("hard_period_limit",
                        f"{'კვირის' if pol['hard_period'] == 'week' else 'თვის'} ბიუჯეტი ({gel(pol['hard_period_max'])}) არ ჰყოფნის",
                        f"Not enough {pol['hard_period']}ly budget ({gel(i.period_spent)} of {gel(pol['hard_period_max'])} used)"))
    if i.mandate.get("paused"):
        sixfail.append(("paused", "შესყიდვები დროებით შეჩერებულია", "Purchases are paused by the payer"))
    if sixfail:
        add(6, "prohibited & hard limits", FAIL, "; ".join(f[2] for f in sixfail))
        deny.extend(sixfail)
    else:
        add(6, "prohibited & hard limits", PASS,
            f"order {gel(total)} ≤ {gel(pol['hard_order_max'])}; period {gel(i.period_spent + total)} ≤ {gel(pol['hard_period_max'])}")

    # 7 — replay / duplicates / rate / risk
    if i.duplicate_active:
        add(7, "replay & risk", FAIL, "this checkout already has an authorized payment")
        deny.append(("duplicate", "ეს შეკვეთა უკვე გადახდილია ან მუშავდება", "Duplicate of an authorized order"))
    elif i.recent_proposals > 8:
        add(7, "replay & risk", FAIL, f"rate limit: {i.recent_proposals} proposals in 10 min")
        deny.append(("rate_limited", "ძალიან ბევრი მოთხოვნა", "Too many requests"))
    elif i.risk_flags:
        add(7, "replay & risk", FLAG, "risk flags: " + ", ".join(i.risk_flags))
        ask.append(("ეჭვი: მაღაზიის ტექსტში საეჭვო ინსტრუქციაა", "Suspicious instructions found in merchant text"))
    else:
        add(7, "replay & risk", PASS, "no duplicate, rate OK, merchant text clean")

    # 8 — shopper confirmation happens at the confirm step (recorded by the caller)
    # 9 — standing entry (AUTO) vs approval (ASK)
    if deny:
        out.decision = "DENY"
        out.deny_code = deny[0][0]
        out.reasons_ka = [d[1] for d in deny]
        out.reasons_en = [d[2] for d in deny]
        add(9, "authority", INFO, "skipped — DENY cannot be overridden by any approval")
        return out

    auto_reasons: list[tuple[str, str]] = []
    used_entries = []
    if not pol.get("auto_enabled"):
        auto_reasons.append(("ამ პროფილზე ავტომატური ყიდვა გამორთულია", "Automatic purchases are disabled for this profile"))
    else:
        standing = {e["sku"]: e for e in i.mandate.get("standing_list", [])}
        for ln in q["lines"]:
            e = standing.get(ln["sku"])
            if e is None:
                auto_reasons.append((f"«{ln['title_ka']}» მუდმივ სიაში არ არის", f"'{ln['sku']}' is not on the standing list"))
                continue
            if e["merchant_id"] != m_id:
                auto_reasons.append(("სხვა მაღაზიაა, ვიდრე სიაში", "Different shop than the standing entry"))
            if ln["quantity"] > e["max_qty"]:
                auto_reasons.append((f"რაოდენობა {ln['quantity']} > {e['max_qty']}", f"Quantity {ln['quantity']} above standing max {e['max_qty']}"))
            if ln["unit_price"] > e["max_unit_price"]:
                auto_reasons.append((f"ფასი {gel(ln['unit_price'])} > {gel(e['max_unit_price'])}", f"Price above standing ceiling {gel(e['max_unit_price'])}"))
            if date.fromisoformat(e["expires"]) < i.today:
                auto_reasons.append(("მუდმივი ნებართვის ვადა გავიდა", "Standing permission expired"))
            last = i.standing_last_use.get(e["entry_id"])
            if last and (i.now - last) < e["min_interval_days"] * 86400:
                auto_reasons.append((f"ბოლო შეკვეთიდან {e['min_interval_days']} დღე არ გასულა",
                                     f"Ordered less than {e['min_interval_days']} days ago"))
            used_entries.append(e["entry_id"])
        if total > pol["auto_order_max"]:
            auto_reasons.append((f"თანხა {gel(total)} > ავტომატური ლიმიტი {gel(pol['auto_order_max'])}",
                                 f"Total above the automatic limit {gel(pol['auto_order_max'])}"))
        if i.auto_spent_today + total > pol["auto_daily_max"]:
            auto_reasons.append(("დღიური ავტომატური ლიმიტი ამოიწურა", f"Daily automatic allowance {gel(pol['auto_daily_max'])} would be exceeded"))
        if not i.saved_card_active and not auto_reasons:
            auto_reasons.append(("შენახული სატესტო ბარათი არ არის — საჭიროა დადასტურება", "No saved test card for automatic payment"))
    if ask:
        auto_reasons = ask + auto_reasons

    if auto_reasons:
        out.decision = "ASK"
        out.reasons_ka = [r[0] for r in auto_reasons]
        out.reasons_en = [r[1] for r in auto_reasons]
        add(9, "authority", INFO, "ASK — payer must approve this exact revision: " + "; ".join(out.reasons_en))
    else:
        out.decision = "AUTO"
        out.standing_entries = used_entries
        out.reasons_ka = ["ზუსტად ეს პროდუქტი მუდმივ სიაშია — წინასწარ დაშვებულია"]
        out.reasons_en = ["Exact item on the standing list; within automatic limits"]
        add(9, "authority", PASS, "AUTO — standing entry " + ", ".join(used_entries) + f"; today {gel(i.auto_spent_today + total)} ≤ {gel(pol['auto_daily_max'])}")
    return out
