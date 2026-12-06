# Firewall planning: Claude Code discussion and decisions

Date: 2026-12-06. Target: proposed Nika-based unified repository. Planning only.

## Consultation performed

Two read-only Claude Code rounds were run with the user's requested `claude-opus-5-5` model and `medium` effort. Both successful JSON responses identify that model. Claude read the merge proposal and selected VeriPay files in round one, then reviewed `AGENT_FIREWALL_PLAN.md` in round two. Nika source was unavailable to both reviewers.

The brainstorming skill was searched for locally and requested through Claude Code. It was unavailable and did not run. The discussion therefore used explicit alternatives, objections, tradeoffs and a second-round reconciliation rather than claiming skill execution.

Initial calls failed with `ECONNREFUSED` because the inherited proxy pointed to local port 9. The successful calls used approved network access with proxy variables cleared only for that process. No persistent proxy settings were changed. No application files, services, purchases or credentials were changed by Claude.

## Decisions reached through discussion

| Question | First review / challenge | Final decision |
|---|---|---|
| Where is independence enforced? | A library within the agent can be bypassed. | Separate broker process; scoped agent identity; service credentials kept behind it; explicitly verify network isolation. Payment authority remains in control/payments. |
| Should user messages be scanned? | Claude initially questioned user injection scanning as redundant with roles. | Scan for privacy, coercion, abuse and role spoofing, with source-aware responses. Legitimate instructions and quoted scams do not become attacks solely because of keywords. |
| Prompt Guard in MVP? | Claude recommended removing it; Codex proposed a bounded evaluation path. | No Prompt Guard dependency on the MVP payment path. Retain an adapter contract and separately time-boxed Georgian feasibility/evaluation milestone. |
| General scam AI? | Scope and detection reliability are weak. | Narrow contextual rules and helpful review first. Do not use Prompt Guard as a fraud detector or build a new ML scam classifier. |
| What does a veto guarantee? | First review said no capture after any recorded veto; Codex challenged the external-dispatch race. | Accepted veto before atomic claim wins. A later requested veto is too late to guarantee prevention; authorized compensation is a distinct action. |
| What should attack tests assert? | First review requested no new ledger rows; that conflicts with audit and releases. | No unauthorized debit/dispatch/disclosure. Denial/audit/reservation-release rows and safe authorized continuation are valid. |
| Encryption scope? | A vault service and key-rotation platform are too large for this task. | Restricted identity module, established AES-GCM library, separate key, opaque references, minimum fulfillment release and explicit cloud-speech boundary. |
| Existing frameworks? | Multiple dependencies would consume the hackathon. | Use interface/testing ideas from LlamaFirewall, Presidio, Promptfoo and PyRIT; no new framework/harness dependency in MVP. Existing pytest asserts effects. |
| Two-minute demo? | First review proposed too many attacks. | Happy sandbox payment, one native-Georgian injection, one detector-miss/payment-denial case. DLP and schema drift are live extras. |

## Concrete gaps added to the plan

- Merchant titles, attributes, names, MCP error messages and exception strings can carry malicious instructions even when descriptions/reviews are quarantined. Use field projection, screening and fixed public error codes.
- Outbound DLP must cover search arguments, external model calls, logs, SSE and TTS, not just stored profile fields.
- Never retain an unavailable classifier result indefinitely; version and expire successful cache entries.
- Pin MCP schemas/descriptions; detect changes before granting calls.
- Move all security-critical mutable state into one transactional authority, rather than only adding an atomic payment ledger beside nontransactional approvals.
- Show unavailable/disabled/not-run states honestly in the dashboard.
- Do not claim independent network enforcement if the Windows demo relies only on credential isolation and broker checks.

## Evidence and limits

The local rule-only probe flagged 3 of 6 synthetic attack texts and 4 of 6 benign texts. These are diagnostic counts with author-supplied labels, not native-reviewed accuracy results. Prompt Guard was not installed or run. No Georgian performance claim for it is supported by this work.

The final plan includes targets for a native-reviewed held-out corpus, voice cases and deterministic API/concurrency tests. These targets have not been executed against a Nika-based unified system because that checkout is not present.

Saved records: `firewall_claude_review_direct.json` (round one), `firewall_claude_final.json` (round two), with the prompts in `firewall_claude_brief.txt` and `firewall_claude_followup.txt`. Reviews are evidence of consultation, not proof that every initial suggestion is correct; the plan incorporates the corrected decisions above.
