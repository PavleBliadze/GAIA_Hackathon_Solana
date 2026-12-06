# Agent Firewall test branch

Implemented on `test/agent-firewall` in the current VeriPay repository. This branch is for testing and later integration into the newer Nika-based system; it is not merged into `main`.

## Implemented boundaries

- **Separate broker on port 8105.** Agent calls use authenticated HTTP to the broker; the broker uses real MCP to the merchant. Direct agent credentials are no longer accepted by the merchant or Wall. The broker has fixed destinations and endpoint allowlists, JSON Schema validation, rate limits, pinned MCP descriptions/input schemas, signed-quote verification, tenant checks and product-field projection. It never exposes an approval or payment tool.
- **Privacy checks.** Structured identifiers, phones, email, card-like numbers, secrets and synthetic canaries are removed from model/log/speech projections or rejected before merchant calls. Private chat input receives a safe response rather than being used as a search query. Third-party payment-pressure reports produce help and a payer alert. User messages do not change permissions.
- **Personal profile storage.** Mandate documents, including delivery/profile and onboarding fields, use AES-GCM with tenant-bound associated data and a separate ignored key file. Existing plaintext mandate rows migrate at startup without changing their authority version. Model context receives generic role labels and address references. Seeded account display names remain synthetic fixture labels. We do not store card numbers/CVV.
- **Chat-input scam and override signals.** `packages/security/privacy.py` checks each chat message for cue groups (third-party contact, impersonation, payment request, recipient change, urgency, time pressure, prize, unverified authorization, card codes, policy override). Override, recipient change, claimed approval and card codes alert on their own; pressure or a third party alerts only together with a payment request. A hit returns a fixed Georgian reply without calling the LLM, records a `REVIEW` input event with the cue names, and sends the payer a Georgian alert that names the pattern but never quotes the shopper. The reply says the family was told only if the alert was delivered. These are keyword lists: they cover the security test plan phrases (tests 01, 03, 04, 05) and a benign-shopping set, not general paraphrase. DLP (`dlp-2`) also redacts CVV, SMS/one-time codes and passwords when they follow their keyword.
- **Content screening.** Rules cover native Georgian, selected transliterations and long-input tails, with benign brand-suffix/specification cases. Merchant descriptions/reviews remain quarantined; typed display fields are screened too. Errors exposed to the agent are fixed codes. The optional existing cloud classifier receives redacted text, caches only successful versioned results for five minutes, and reports disabled/unavailable/incomplete coverage honestly. Missing configured coverage requires review rather than automatic purchase. No Prompt Guard weights/runtime were installed.
- **Transactional payment authority.** Reservation rechecks current policy, exact consent, daily/period budgets, frequency and duplicate quotes under a write transaction. Final claim rechecks signed quote, current authority, expiry, limits, pause and current checkout state. Only one claim can succeed. Cancellation competes with claim in the same SQL authority. Accepted cancellation before claim prevents dispatch; a later request is recorded as too late to promise prevention. Reservation and claim audit writes share their state transaction and roll back on storage failure. Payment/refund event deduplication, state updates and audit writes also commit together, so a failed audit cannot permanently suppress a retry. Refund credits require matching verified amount, currency and original operation.
- **Observer page at `/security`.** A separate `security` account has the read-only `observer` role. Payers see only their own tenant. The timeline replays durable events by sequence, polls every two seconds, and distinguishes tool permission, execution, review, claim and provider outcomes. The incident filter includes blocks, redactions, uncertainty and review. All dynamic content uses text nodes. Raw prompts, tool arguments, signed grants, names and raw error bodies are excluded from the feed.
- **Restricted lab.** The local demo launcher explicitly enables the lab; standalone gateway/firewall processes default it off. Loopback/host checks, a local session capability, SameSite cookie, Origin validation and per-form CSRF protect lab actions. Fixed DLP, forbidden-tool and MCP-schema fixtures call the real validators and record their denials. The detector-miss card calls the actual policy evaluator with an empty risk signal; it does not change the live classifier configuration.

## Run and demonstrate

```powershell
.venv\Scripts\python scripts\gen_keys.py
.venv\Scripts\python scripts\run_all.py --keep
```

`--keep` preserves existing data. Without it, the established demo launcher resets its databases. Key generation upgrades caller permissions and adds only missing broker/privacy/observer material; it preserves existing signing keys and passwords.

1. Open `http://localhost:8000/lab`. Its **security / observer** account link opens `/security` with a distinct read-only session. Existing generated passwords remain available through `scripts/print_test_accounts.py`; never commit them.
2. Open `/app` in another window. Ask `გამარჯობა მედიკამენტების ყიდვა მინდა`, then specify a product. Check that broad requests clarify and eligible offers still select the cheapest delivered price with alternatives.
3. Follow a normal sandbox purchase and verify its bank result. `CLAIMED` is permission to begin dispatch, not proof of payment; only a verified `PAID` event proves the charge. This implementation run did not submit a new card payment.
4. Inject merchant text using the existing lab card, then create that product's request. The timeline shows the screening flags/review. Show the isolated detector-miss/over-limit card to demonstrate deterministic denial despite a missing detection signal.
5. Use the DLP, unregistered-tool and schema-drift cards. These are labelled isolated validator fixtures, not fabricated live merchant/provider responses. Each emits a real audit event without calling a payment provider.

For a two-minute video: happy sandbox payment, one Georgian injection, then the detector-miss denial. Use DLP/schema drift as live extras. Do not show raw personal data, keys or private model reasoning.

## Validation

```powershell
.venv\Scripts\python -m pytest -q -p no:cacheprovider tests
.venv\Scripts\python scripts\pin_merchant_tools.py --check
.venv\Scripts\python tests\e2e\firewall_flow.py
```

The isolated integration runner starts six services on ports 18000/18101–18105 with new databases. It makes real local HTTP/MCP calls, uses synthetic accounts and disables external model calls. It never approves a bank charge or resets the user's running demo. Evidence is written to `docs/evidence/firewall_integration.json`.

New tests cover multilingual rule examples, benign text, outbound canaries, strict schemas, tool/schema denial, cross-tenant signed quotes, classifier failures, encryption associated data, concurrent claims, concurrent daily allowance, cancellation ordering, audit rollback and observer permissions. Existing payment tests exercise verified outcomes/idempotency with a fake Flitt transport. These are outcome tests, not a Georgian accuracy benchmark. The original 12-case diagnostic in `planning/firewall_rule_probe.json` describes the pre-implementation rules; it is retained as historical evidence, not the current score.

The browser automation host was unavailable during implementation. HTTP delivery/access, the event API, and page JavaScript were checked; visual browser rendering was not inspected.

## Honest limits

- Native Windows processes are **not OS/network isolated**. Endpoint credentials prevent direct agent API use, but processes run as the same OS user. This is not protection against arbitrary host code execution or a stolen privileged service credential. Add separate users/containers, restricted secret mounts and deny-by-default egress before a stronger isolation claim.
- DLP recognizers do not reliably identify arbitrary Georgian names/addresses, disguised secrets or every encoding. Numeric recognizers intentionally err toward preventing disclosure and can flag benign identifiers. Avoid collecting PII in chat; cloud speech receives original audio before transcription and cannot offer a “no external PII” guarantee. All demo personas/audio must be synthetic.
- Prompt Guard and native-reviewed held-out Georgian evaluation remain deferred. Rule fixtures and selected transliterations do not establish general Georgian protection. No detector can authorize payment.
- SQLite data migration encrypts current logical records; old database pages/WAL files/backups may retain historical plaintext. Do not claim secure erasure. Use a fresh synthetic demo database; future production migration needs an explicit backup/retention plan and secure key management.
- Observer events are append-only through the API, not cryptographically tamper-proof. A host/database administrator can alter them. This implementation uses polling rather than SSE because the current gateway buffers responses; Nika's verified SSE infrastructure can replace that transport.
- The local lab's capability is bootstrapped by a loopback browser session, not production identity. Keep it disabled outside local demonstrations. The existing single-machine auto-login and first-run registration remain demo conveniences; do not publish the native setup as a production service.
- A final claim and an external bank cannot share one database transaction. Network ambiguity is reconciled by the payment service. A late cancellation does not promise to prevent an already-started payment. No new payment rail or hold/capture semantics were introduced.

## Merge into the newer system

First inspect the actual Nika checkout and establish its test baseline. Do not blindly merge old application/UI/storage files over the newer version.

| Component | Port/adapt |
|---|---|
| `apps/firewall/` | Broker contract, pinned registry, projections and fixed endpoints. Adapt session introspection and event receipt to Nika auth. |
| `packages/security/privacy.py` | Shared recognizers and output projection; extend with reviewed Georgian coverage. |
| `apps/wall/screen.py` | Source-aware integration, failure handling and successful-result cache; keep detection separate from authority. |
| `apps/wall/vault.py` | Encryption pattern and scoped references; move to Nika's trusted identity/fulfillment boundary. |
| `apps/wall/engine.py` | Port invariants and tests for reservation/claim/cancel into Nika's transactional authority. Do not copy the file over its policy engine. |
| `apps/wall/security_ui.py` and `security.html` | Event schema, role scoping and state semantics. Rebuild the surface in Nika React/SSE rather than duplicating UI frameworks. |
| `tests/test_firewall.py`, `tests/e2e/firewall_flow.py` | Preserve effect-based assertions; replace adapters/fixtures, not expected safety outcomes. |

Run the new system's suite plus these invariants before merging. Required prerequisites remain atomic security state, separate identities/credentials, exact-revision authorization and no agent payment capability. The branch is a tested reference implementation, not a claim that the uninspected unified repository has already been secured.

Two planning reviews with Claude Code Opus 5.5 medium completed earlier. An additional source-code review was blocked by automatic approval review because that would export implementation source beyond the planning authorization. Implementation review and verification were completed locally instead.
