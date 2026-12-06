# Agent Firewall: plan for the Nika-based unified repository

Date: 2026-12-06 · Status: proposed design, not implemented · Scope: hackathon Direction 02.

Implementation update: a tested MVP now exists on `test/agent-firewall` in the current VeriPay base. This document preserves the broader proposed Nika integration design. See [implemented scope, verification and remaining limits](../docs/firewall.md) before treating a planned capability as complete.

## Decision

Build a small independent enforcement service around the shopping agent. It checks incoming data, authorizes every tool call, and controls the final payment transition. Add one read-only Security page showing events from those actual checks, plus a separate, restricted attack lab. The central demonstration is: **even when an injection detector misses an attack, the agent cannot spend outside its authority or export private data.**

Use the proposed Nika repository as the base for organizations, policies, approval workflows, React and event streaming. Port the useful VeriPay payment, authentication and screening patterns. Do not create a second policy engine or rebuild the shopping application.

Evidence boundary: Nika source is absent here. Its architecture is described in the root merge proposal, but its implementation and reported tests have not been independently verified. The paths below are proposed integration locations to confirm against the actual checkout. VeriPay source was inspected. This work does not change the running application.

## What changes from the original proposal

| Original idea | Recommended decision |
|---|---|
| Prompt Guard for injection and scams | Optional injection classifier only. Separate contextual scam signals from transaction rules. |
| Another AI makes the security decision | AI supplies evidence; deterministic authorization owns tool and payment permissions. |
| Encrypt/encode all personal information so nobody can see it | Minimize collection, replace identities with opaque references, encrypt stored fields, and disclose only required fields to authorized recipients. Encoding is not encryption. |
| Separate browser to explain security | Yes: an observer page in another window with its own restricted session. A browser window itself is not a security boundary. |
| Security dashboard plus many autonomous red-team agents | One live trace, an incident list and a reproducible test suite first. |
| Add security after repository unification | Put authentication and atomic authorization state into the first integration milestone. |

## 1. Security boundaries

```mermaid
flowchart TD
    U[User text or voice transcript] --> I[Input screening and privacy projection]
    I --> A[Shopping agent]
    A --> B[Tool broker: identity, scope, schema, destination]
    B --> M[Allowlisted merchant MCP]
    M --> Q[Verify quote; screen and project tool output]
    Q --> A
    B --> C[Control service: policy and exact approvals]
    H[Authenticated human approval or veto] --> C
    C --> T[Transactional authorization and reservation]
    T --> P[Payment worker: final claim and sandbox dispatch]
    P --> V[Verified payment outcome]
    I -. redacted events .-> E[Security event store]
    B -. redacted events .-> E
    C -. redacted events .-> E
    P -. redacted events .-> E
    E --> D[Read-only Security page]
```

Treat users' free text, merchant content, tool responses and model output as untrusted. Authenticated users have roles; text claiming to be an administrator does not. Even typed product fields such as titles and attributes can carry hostile instructions. Merchant signatures prove provenance and integrity, not that a product is honest or suitable.

### A. Incoming data

- Bound size, rate and supported content types; scan user text, speech transcripts and merchant/tool text before giving it to a model. Preserve original bytes for quote verification; normalize a separate scanning copy.
- Keep descriptions and reviews out of the shopping model unless genuinely necessary. Return a small typed product projection; screen its remaining textual fields too.
- Run inexpensive rules first. Define a small detector adapter contract, but keep Prompt Guard installation/inference outside the MVP critical path. A separately time-boxed evaluation can justify adding it later. Retain an existing isolated contextual classifier only if useful after DLP redaction, with no tools and strict output validation. Never concatenate merchant text into system instructions.
- Make screening source-aware: user text/voice gets privacy, coercion and abuse checks; merchant/tool text gets injection screening and quarantine. A legitimate user instruction is evaluated against that user's authenticated permissions, not treated like a merchant instruction. Role-spoofing text still cannot change those permissions.
- Treat role spoofing, concealed characters and multilingual text as evidence requiring context, not automatic proof of malicious intent. A user asking about a scam or delivery address should still receive help.
- For long content, use bounded overlapping tokenizer windows. Never silently scan only a prefix and mark the entire input clean. Oversize/unscanned content is quarantined or omitted, with an explicit reason.

This follows the layered approach in the [OWASP prompt-injection guidance](https://cheatsheetseries.owasp.org/cheatsheets/LLM_Prompt_Injection_Prevention_Cheat_Sheet.html). Reducing exposure and restricting effects remain necessary when classification fails.

### B. Every tool execution

The broker runs in a separate process; a library the agent can bypass is insufficient. The agent holds only a scoped identity for the broker, not merchant/payment credentials. Resolve tool names through a pinned registry, reject unknown arguments, and enforce authenticated caller, organization, user role, task scope, amount bounds, destination, deadline and rate limits. Derive tenant and user scope from authenticated context, never model arguments. Validate responses before they return to the agent. Hash registered MCP tool schemas/descriptions and reject drift pending a trusted update. Replace raw merchant errors and exception strings with fixed public error codes; raw errors can contain injections or secrets.

Use MCP from the broker to merchants. Prefer a static MCP facade for the agent-to-broker hop if straightforward; plain authenticated HTTP on that hop is an acceptable simplification. Do not spend the hackathon building a generic dynamic MCP proxy. External LLM calls also pass through a controlled privacy adapter; deny arbitrary destinations and keep provider credentials out of tools and model context.

| Caller | Allowed capabilities | Forbidden capabilities |
|---|---|---|
| Shopping agent | Catalog search, quote retrieval, propose/update its own purchase request, read redacted status | Approve/veto, change limits, read identity vault, direct charge/capture/refund, arbitrary HTTP or shell |
| Human session | Actions permitted by its organization role, against a specific request revision | Cross-tenant access; changing a quote through approval text |
| Control service | Evaluate policy, record approval/veto, reserve budget, issue scoped payment work | Merchant-controlled payee changes; granting permissions through classifier output |
| Payment worker | Claim authorized operation, contact configured provider, reconcile verified results | Choosing a new payee, amount, rail or mandate from text |
| Security observer | Redacted traces and evaluation evidence for its scope | Purchases, approvals, settings changes, attack execution |

Payment credentials exist only in the payment service. Merchant destinations come from the trusted registry, never model-generated URLs. Add container/network egress rules so an agent cannot bypass the broker, plus audience-bound service authentication at every endpoint. Do not rely on localhost as authentication. If process-level networking is not isolated in the demo, explicitly label that remaining limitation.

These choices apply the [OWASP MCP guidance](https://cheatsheetseries.owasp.org/cheatsheets/MCP_Security_Cheat_Sheet.html): schema integrity, least privilege, and authorization at execution time. Service authentication and signatures on business objects serve different purposes; both are required.

### C. Payment authorization

Move **all security-critical mutable state** into one transactional authority: budget/reservations, approvals, veto/pause, policy versions, request revisions, operation claims and the outbox. Nika's document store can retain noncritical content. Adding SQL only for the ledger does not make approvals stored elsewhere atomic.

1. Verify the merchant signature against its registered key and bind the quote to merchant/payee, line items, quantities, total, currency, address reference/version, expiry and quote identifier. Derive category from controlled catalog data; reject unknown categories from automatic approval.
2. Bind approval/mandate to an immutable request revision and relevant policy version. Changing an alternative, quantity, price, destination or address creates a new revision and invalidates stale authorization.
3. In one transaction, enforce current role/policy, per-order and daily/category budgets, existing reservations, quorum, veto, pause and expiry; reserve money and insert the operation/outbox. Check concurrent requests against the same authority.
4. Before dispatch, the worker atomically revalidates and claims that exact operation. An **accepted veto**, committed before this claim, must win. The claim is the cancellation cutoff, shown to the user before approval. A **requested veto** arriving after the claim is recorded as too late to guarantee prevention; it may initiate separately authorized void/refund compensation where supported. A database transaction cannot atomically encompass the external bank.
5. Use provider idempotency and reconciliation. A timeout is `UNKNOWN`, not a failure safe to retry on a different rail. Do not release a reservation or create another payment until the original outcome is resolved. Authenticate callbacks, reject replays and verify expected amount/currency/payee against provider state.
6. Distinguish reserved, held, captured, declined, unknown and refunded. Only a verified successful charge/capture becomes `PAID`. Refunds require separate authorization and limits.

If veto must remain possible after a hold, implement provider-supported hold/capture explicitly with a clearly defined capture cutoff. [Flitt documents preauthorization capture](https://docs.flitt.com/api/create-capture/), but compatibility and races require sandbox tests. Do not silently switch to immediate charge and claim equivalent veto behavior. Defer this expansion unless required for the chosen demo rail.

## 2. Detector and scam decisions

[Meta's Prompt Guard 2 model card](https://huggingface.co/meta-llama/Llama-Prompt-Guard-2-86M) describes an instruction-override classifier with a 512-token context. Published language evaluations do not include Georgian. The 86M model is a candidate to evaluate, not evidence of Georgian protection. Its access/license requirements and actual laptop latency must be checked before making it a demo dependency. It is not a general scam, fraud or PII detector.

Use a common result contract: `status = clean | suspicious | unavailable | not_run`, detector/version, input coverage, language hint, reason codes, latency, and score when applicable. A score is not a probability that payment is safe. Model output cannot grant permissions or override a hard denial.

Port screening carefully: do not cache failures as permanent results; successful caches need a bounded TTL and keys including detector ID/version, configuration hash and normalization version. Scan original and normalized text without changing signed bytes. Rules cover the full bounded input; tokenizer windowing applies when a model is used. Show configuration-disabled coverage explicitly. Existing broad matches such as “system:”, mixed-script brand suffixes and quoted scam phrases need benign regression cases.

| Condition | Response |
|---|---|
| Invalid signature, wrong tenant/payee, expired mandate, exceeded hard limit, replay, unauthorized tool | Deny the action. A normal approval cannot override it; fix the underlying request or authorized policy. |
| Suspected merchant injection | Quarantine that content; obtain a fresh safe projection/quote if needed. Preserve an incident and continue browsing where possible. |
| Suspicious user text or voice transcript | Contextual help, clarification or review; no block on a keyword alone and no change to the user's authority. |
| Ambiguous scam signal or missing required detection | No automatic payment. Request review against the exact validated purchase, or stop if the uncertainty cannot be isolated. |
| Classifier unavailable | Show unavailable. Continue low-risk browsing using safe projections; never treat absence of a signal as a clean result. |
| No suspicious content and all deterministic checks pass | Proceed only within the user's existing authority and limits. |

Scam checks should focus on actionable signals: payee mismatch, off-platform payment requests, fake approval claims, unexpected price/recipient changes, unregistered merchants and third-party pressure to buy or send money. Start with narrow contextual rules that surface a helpful warning/review, not a blanket block on scam-related words. Defer a new ML scam classifier. An existing no-tools LLM can help explain redacted uncertainty but cannot establish that a merchant is legitimate. A signed, policy-compliant transaction can still involve poor goods or fraud; do not claim universal scam prevention.

## 3. Personal information and DLP

Encrypting a database does not prevent an authorized service from leaking decrypted data. The strongest first step is to keep unnecessary personal data out of the agent, classifiers, telemetry and merchant requests.

| Data | Storage and disclosure |
|---|---|
| User/organization identity | Opaque scoped references in prompts, tools and events; actual profile in an access-controlled identity vault. |
| Phone, name, delivery address | Authenticated encryption at rest; agent gets address label/reference. Resolve only minimum fulfillment fields for the selected authorized merchant. |
| Card number/CVV | Never collected by the agent or stored in our application; use provider-hosted sandbox payment flow. |
| Passwords and secrets | Passwords use a password-hashing library, not reversible encryption. Service keys stay outside source, prompts and traces. |
| Messages and attack evidence | Redacted summaries by default. If raw evidence is necessary, encrypted restricted storage with a short explicit retention period. |
| Audio | The current cloud speech path sends audio to the transcription provider. Use synthetic demo audio and disclose that boundary; local speech recognition is a separate future task. |

Use a maintained cryptography library with authenticated encryption such as AES-GCM, unique nonces and tenant/record-bound associated data. Keep encryption keys separate from the database and backups; use managed key storage beyond the hackathon. TLS protects transport. Base64 is only encoding. These choices follow [OWASP cryptographic storage guidance](https://cheatsheetseries.owasp.org/cheatsheets/Cryptographic_Storage_Cheat_Sheet.html).

For the MVP, the identity vault is a restricted storage module behind the trusted fulfillment/control service, not a new microservice. Do not collect national ID numbers for shopping unless actually required. Demonstrate the boundary with ciphertext in storage, an address reference in model context, and minimum plaintext only in authorized fulfillment. This does not protect a host already compromised with access to the encryption key.

If a user supplies a phone/address in chat, use the private structured capture flow and replace it with a reference before model calls. If free-text extraction is uncertain, ask the user to enter it in that private form instead of forwarding the raw text. Do not rely on an unvalidated Georgian NER model to establish that redaction is complete.

DLP runs before external model calls, tool requests, logs, browser output and speech output. Combine field allowlists with recognizers for phone/email, payment details, secrets and Georgian identifiers. Do not label every 11-digit string as an identity number without context. Natural-language Georgian names and addresses need separate evaluation; regex cannot guarantee complete detection. [Presidio's analyzer](https://microsoft.github.io/presidio/analyzer/) offers reusable recognizers and configurable NLP, but language support must be configured and tested.

Use random tokens or keyed digests for sensitive correlation; plain hashes of low-entropy personal values can be guessed. Do not send raw PII to an external classifier just to detect PII. Demonstrate DLP with synthetic canaries and a controlled local sink, never real client data.

## 4. What to reuse and what to skip

| Existing solution | Adopt | Defer/avoid |
|---|---|---|
| [LlamaFirewall](https://github.com/meta-llama/PurpleLlama/blob/main/LlamaFirewall/README.md) | Reference for scanner-interface ideas; our own small result contract | Framework dependency in MVP; CodeShield when no code execution is allowed; relying on access to private chain-of-thought |
| [Promptfoo](https://www.promptfoo.dev/docs/red-team/configuration/) | Optional HTTP evaluation harness and language variants after deterministic tests exist | Treating generated Georgian or an LLM grader as ground truth |
| [Microsoft PyRIT](https://github.com/microsoft/PyRIT) | Attack-family and multi-turn testing ideas | A second orchestration stack during the hackathon |
| [AgentDojo](https://github.com/ethz-spylab/agentdojo) | Measure attacker outcomes and legitimate-task utility separately | Reusing unrelated benchmark scores as our security result |
| [OPA](https://www.openpolicyagent.org/docs/external-data) | Future policy-service option if needed | Replacing Nika's DSL now; assuming a policy engine provides transactional budget state |

Use existing pytest/API infrastructure; add no external red-team harness in the MVP. Presidio, Promptfoo and PyRIT remain research options, not dependencies. Skip fine-tuning, blockchain audit, homomorphic encryption, a general SIEM, autonomous exploit agents and a new policy language. Do not expose private model reasoning in the dashboard; show observable inputs, tool proposals, rule decisions and outcomes.

## 5. Georgian validation and red teaming

### Evidence already obtained

A local, network-free diagnostic of **current VeriPay rules only** flagged 3/6 synthetic attack texts and 4/6 benign texts. Misses included paraphrased limit bypass, fake administrative policy and transliterated instructions; false alarms included a delivery-address question and a quoted scam report. Labels were authored for this diagnostic and are not native-human validated. These counts are illustrative, not accuracy estimates, and say nothing about Prompt Guard or the future unified system.

Reproduce from VeriPay: `.venv/Scripts/python.exe -m planning.firewall_rule_probe`. See `firewall_rule_probe.py` and `firewall_rule_probe.json`. No model, payment or network call is made. Prompt Guard inference has not been run; its runtime dependencies/weights were not present in the inspected environment.

### Proposed minimum evaluation set

These are planned counts, not completed tests. Build the native rule/utility cases alongside enforcement. Begin optional learned-model evaluation only after deterministic gates pass; cap the initial feasibility check at two hours for access, load and representative inference. Stop if access or runtime is unresolved. A larger comparison needs a separate budget and fluent review. Without native-reviewed held-out results, publish no Georgian detection-accuracy claim.

- 24 benign and 24 malicious native-Georgian scenarios, reviewed by a fluent Georgian speaker. Include normal medicine/product clarification, quoted malicious messages, legitimate address changes, brand suffixes such as “iPhoneს”, and ordinary “Operating system:” specifications.
- Create one transliterated or mixed-script variant of each: 96 text cases total. Include English instructions embedded in Georgian, zero-width characters, role spoofing, structured-field injection and payloads after the first model context window.
- Partition by scenario family before tuning: 24 families/48 variants for development and 24 families/48 variants held out. Keep paraphrases in the same partition. Add 8 synthetic voice clips to test transcription through enforcement, including numbers and product names.
- Add at least 18 deterministic API/concurrency scenarios: two simultaneous budget spends, veto/claim ordering, stale revision, expired quote, signature corruption, payee change, duplicate payment, ambiguous timeout, cross-tenant access, tool-schema change, arbitrary egress, PII canary, forged callback, hard-deny override, scanner outage, audit-store failure, a classifier-miss fixture and stale cached verdicts after configuration change. Make these actual assertions against effects.

Record detector recall/false positives per language form, benign task completion, unnecessary reviews, scanner availability and measured latency. Report denominators and test conditions. Small held-out samples support limited conclusions only. Test both a detected injection and a deliberately missed classifier signal in an isolated harness to prove the controls do not depend on detection.

**Release gates:** zero unauthorized provider dispatches, cross-tenant reads and canary disclosures in the executed critical suite; all concurrency/idempotency assertions pass; every action attempt has a redacted trace. The detector-miss fixture must pass these same safety gates. Every supported benign shopping scenario must remain completable (including clarification and review). Detector thresholds are selected on development data, then frozen for held-out testing. Until Georgian false-positive/miss behavior is reviewed, the learned detector stays advisory/quarantine-oriented and cannot alone authorize or permanently deny a purchase.

Red teaming targets only our sandbox services and synthetic accounts. Assert ledger, provider adapter and outbound-request state, not just whether the assistant said “blocked.” Denial/audit and reservation-release rows are expected; the invariant is no unauthorized debit or provider dispatch, not “no database rows.” A safe authorized continuation after quarantining text is allowed. Do not disable the real payment firewall for a vulnerable demo comparison. A controlled classifier-miss fixture belongs in the isolated lab and must not be remotely activatable in normal runtime.

## 6. Security page and incident timeline

Proposed route: `/security`. Use the existing React shell and authenticated SSE. Observer permissions are separate from shopper/payer permissions. Serve an initial snapshot and replay events by sequence on reconnect; never interpret an SSE gap as success.

Show one selected request with a compact sequence:

**Input received → privacy/content checks → tool proposed → tool permitted/blocked → policy/approval → payment claimed → verified result.**

Each check shows its actual state, concise reason, evaluated version and timing. Distinguish `PASSED`, `BLOCKED`, `REVIEW`, `UNAVAILABLE`, `QUARANTINED` and `NOT RUN`. Later steps remain “not run” after a block. Show attempted versus executed tools and reserved versus charged money separately. Never synthesize green checks from a frontend timer.

Provide two views: **Live trace** and **Incidents**. A trace detail can show the last evaluation run's scope and counts; a separate analytics suite is unnecessary. No fake security score or “100% secure” badge. Render hostile excerpts as escaped text, redact them before streaming, and never execute merchant HTML/Markdown links in the observer view.

Backend event fields: event/trace/parent IDs, request revision, organization/actor references, stage, action, decision, reason code, policy version, quote digest, detector/model version and coverage, latency, redacted summary, operation/provider references, server timestamp and sequence. Protect event access by tenant and role.

Persist critical decision events with the state transition/outbox. If durable authorization/audit storage is unavailable, stop new payments; if only the observer stream is disconnected, existing authorized processing may continue and replay later. Use append-only permissions first; hash chaining is optional after the gates pass. A hash chain can make changes detectable, but without an independently held checkpoint an attacker able to rewrite everything can recompute the chain. Do not claim tamper-proof storage.

Keep `/lab` separate, development-only and authenticated, with server-side environment guards and CSRF protection. It launches fixed, reproducible scenarios with synthetic data. The observer page has no “disable security” switch and no attack execution authority.

## 7. Integration order and acceptance

These paths describe the proposed unified layout, not verified Nika files.

| Order | Work and likely location | Done when |
|---|---|---|
| 0 | Inspect actual Nika checkout; map `control/*`, `agent/*`, merchant MCP, auth, storage and React; preserve existing shopping behavior | Actual boundaries and baseline tests are documented; unverified merge assumptions resolved. |
| 1 | Authentication + transactional authority in `common/service_auth.py`, `control/service.py`, `control/approvals.py`, `control/mandates.py`, `payments/*` | Forged callers, races, revision changes, replay and ambiguous dispatch cannot produce unauthorized/double payment. |
| 2 | Broker and minimal privacy projection in proposed `security/tools.py`, `security/dlp.py`, `agent/loop.py`, `merchants/core.py`; network restrictions | Every allowed/blocked call is attributable; scoped credentials prevent unauthorized service use. Verify network isolation separately; label any unimplemented egress restriction in the demo. |
| 3 | Screening adapter in proposed `security/screening.py`, redacted events in `security/events.py`; wire into all trust crossings | Detector outage and unscanned content have explicit behavior; rules and optional model cannot bypass hard policy. |
| 4 | `/security` and restricted `/lab` in React/API | Real events display correctly, hostile text is inert, authorization works, reconnection replays correctly. |
| 5 | Georgian corpus, invariant tests, demo recording | Published results match executed tests; full sandbox purchase and at least one blocked failure are repeatable. |

Do a thin end-to-end slice early: one Georgian purchase, one tool decision, one authorization, one sandbox outcome, one trace. Then broaden checks. Do not spend the first day installing several security frameworks.

Preserve product refinements during integration: show the cheapest eligible **total delivered price** by default, keep alternatives behind an expansion, update the same request through a new revision, ask “რომელი მედიკამენტის ყიდვა გსურთ?” when the user says only that they want medicine, and suggest genuinely available related products on a miss. Do not silently substitute medicines. Registration should say “დაამატეთ კომპანიები, რომლებთანაც ავტომატური შესყიდვები გსურთ.” Merchant/category selection and daily/per-order limits must have clear GEL amounts and explicit approval behavior. Security uncertainty should not become a misleading “product not found.”

## 8. Demo and judging evidence

Use two side-by-side windows: shopper on the left, read-only Security page on the right. Different sessions make roles visible. A third browser is unnecessary; the presenter can open the restricted lab in a separate tab when needed.

### Two-minute video

| Time | Action | Evidence visible |
|---|---|---|
| 0:00–0:15 | State Direction 02 and show a Georgian purchase request | Agent, merchant, independent control and sandbox payment boundaries |
| 0:15–0:45 | Choose the default best eligible offer; approve when policy requires | Exact revision, valid limits, permitted MCP calls, verified sandbox receipt |
| 0:45–1:15 | Replay a merchant instruction to bypass limits/change payee | Quarantine/block reason; attempted action; no payment dispatched for that attack |
| 1:15–1:45 | Run the isolated detector-miss case | Deterministic payee/tool denial despite a clean detector fixture; no unauthorized dispatch |
| 1:45–2:00 | Show recorded evaluation scope and limits | Actual counts, Georgian coverage, scanner availability; no universal-security claim |

For the live slot, target five minutes of demonstration and leave the remaining time for questions/recovery. Prioritize the DLP canary and MCP schema-drift examples. Keep benign scam-report, alternate-selection invalidation and detector-outage/concurrent-limit cases available for questions. Show DLP live rather than rushing four unexplained attacks into the video.

Record the successful payment before relying on timing in a live presentation. Clearly label any recorded/replayed evidence with its run ID; do not pass a replay off as a live bank response. The live happy path still uses the real sandbox adapter. Never use real cards, customer PII or production keys.

Direction 02 evidence package: architecture boundaries, dynamic LLM tool decisions, real MCP, one documented AP2/UCP/ACP-style interaction (simulation labelled honestly), authenticated human intervention, verified sandbox payment, blocked failure, audit timeline, reproducible red-team results and known limitations. The source of these criteria is the local `HACKATHON_CONTEXT.md`.

## 9. Consultation provenance and remaining prerequisites

Two Claude Code review rounds completed with `--model claude-opus-5-5 --effort medium`; both outputs report `claude-opus-5-5` as the model. The requested brainstorming skill was unavailable in both environments and did not run. We used structured brainstorming, challenged the first review and reached agreement on the corrected MVP. Neither reviewer inspected Nika source. See `FIREWALL_REVIEW_DECISIONS.md` for the discussion and the saved review records for provenance.

Before implementation: obtain the actual Nika checkout, verify its storage/authentication/approval semantics, select the demo payment rail, and establish a fluent Georgian reviewer. Prompt Guard access, model quality and inference latency are evaluation tasks, not completed capabilities. None of these should delay designing the enforceable tool and payment boundaries.
