# GAIA 2026: Project options (Claude × GPT Astra)

How this was made: Claude and GPT Astra (`gpt-6-astra` via the local Codex CLI, read-only) each researched GitHub, Hugging Face, arXiv and hackathon showcases independently. We then exchanged findings and critiqued each other's picks over two rounds. Full raw reports are in the session scratchpad. This file is the converged result. Read it together with `HACKATHON_CONTEXT.md`.

---

## 0. Rules we both insist on (apply to every option)
- **There is no repo to fork.** The rules forbid projects created before the event and ready-made agentic-commerce toolkits. Existing repos are **references and libraries only**. Create a **fresh repo on Dec 5** and put a **provenance table** in the README: dependency, license, purpose, what we wrote.
- **"Agent firewall + budget + human approval" is a commodity.** At least 6 open-source prototypes from autumn 2026 already do it (see §3), and many GAIA teams will build it. It is the **floor, not the differentiator**.
- **Common architecture:**
  ```
  Georgian UI → tool-calling agent → MCP server → INDEPENDENT policy/control service
              → checkout/payment/refund service (owns secrets) → Flitt sandbox
              → persistent operations table + audit log
  ```
  The agent proposes actions, the control service decides, and the payment service executes. The LLM never sees payment tokens.
- **Rails:** use the **Flitt sandbox** (works with no registration: merchant `1549901`, secret `test`, approve and decline cards, signed callbacks with retries, `/api/reverse` refunds with a `reverse_id` for idempotent retry). Use TBC Checkout only if mentors give credentials. Put the rail behind a `PaymentAdapter`, so the pitch reads "AP2/UCP/ACP on local GEL rails". That answers the organizers' "fragmentation" challenge.
- **Autonomous payment, not a payment link.** Use Flitt's saved-card flow: one consented first payment returns a `rectoken`, and later payments run with no customer redirect. TBC has the same feature with `saveCard`/`recId`. The organizers explicitly say "chatbot + payment link is not enough".
- **Engineering correctness:**
  - A timeout means **"unknown, reconcile"**, never "failed, retry", so there is no double charge.
  - Duplicate callbacks are ignored by operation ID.
  - Budget is reserved transactionally before payment.
  - The quote binds merchant, items, total, delivery and expiry, and is revalidated right before payment.
- **Hard gates:**
  - Hour 4: payment, status, callback, decline and refund work **without** the agent.
  - Hour 12: the agent buys through MCP.
  - Hour 24: the concept-specific feature works.
  - Then: tests, README and rehearsal.
  - If a gate slips, cut features. Never cut verification or the independent control.
- **Honest claims:** never say "100% injection protection". Label simulated parts (delivery, couriers) as mock.

---

## 1. Shortlist

Scores are our estimates for a well-executed 2-day MVP (1–5) on the three official criteria: Business/Georgian/Innovation | Design/Technical | Security/Stability.

### Option 1: 🎁 Gift Rescuer (our joint #1)
**Pitch:** "Your agent buys the New Year gift, and puts things right when it arrives broken."
- **User:** Georgian shoppers buying fragile gifts (ceramics, glassware) before New Year and Christmas, served by one cooperating homeware merchant. The timing is real: the demo falls 25 days before New Year.
- **Directions:** **05** primary, plus 01, 02 and 04, and a small 03 merchant endpoint.
- **Stack:** ACP imitation (checkout sessions, delegated-payment allowance) + MCP + Flitt. A VLM (Claude/GPT vision API, or Qwen2.5-VL-7B if GPUs exist) extracts evidence only. A deterministic merchant refund policy decides. AP2 mandates are a stretch goal.
- **Flow:**
  1. Georgian request with a budget.
  2. The agent compares and pays autonomously with the saved token.
  3. Payment is verified (payment ID, status, signed callback).
  4. Simulated delivery.
  5. A photo of the item.
  6. The agent extracts observations, or asks for another photo if the evidence is ambiguous.
  7. The merchant policy computes the partial refund.
  8. The refund is executed through Flitt.
  9. A replacement is offered within the remaining mandate, otherwise the human approves.
- **Differentiators:** lifecycle beyond checkout, correct **partial** refunds, honest handling of uncertain evidence, and the **lost-response refund test** (described next).
- **Signature tech moment:**
  - The refund request reaches Flitt, then we **drop the response**.
  - The system reconciles and retries with the same `reverse_id`.
  - The dashboard shows **exactly one refund**.
- **Judge participation:** a judge picks the intact mug or the chipped one (a safe, prepared sample) and holds it to the camera. That choice changes the agent's decision.
- **Demo (~8 min plus Q&A):**

  | Time | Beat |
  |---|---|
  | 0:00–1:00 | Request and policy |
  | 1:00–2:30 | Compare and pay |
  | 2:30–3:15 | Verification |
  | 3:15–4:30 | Judge's sample |
  | 4:30–5:30 | Evidence → policy |
  | 5:30–6:45 | Partial refund with dropped response and reconcile |
  | 6:45–8:00 | Replacement and approval |
- **Must have:** one merchant, 2–3 SKUs, purchase, photo evidence, refund policy, partial refund, escalation, lost-response recovery.
- **Nice to have:** replacement purchase, AP2, voice, several recipients.
- **Cut:** AI-forgery detection, custom escrow.
- **Risks:** VLM inconsistency, and confusion over who may refund. The buyer agent *submits a claim*, and the **merchant's** policy service authorizes it.
- **Solana add-on:** an alternative Devnet USDC purchase with a merchant-authorized refund, verified on-chain.
- **Scores:** 5 | 4 | 4

### Option 2: ⛷️ Ski Guesthouse Restock
**Pitch:** "Prepare the guesthouse for tomorrow's guests, even when a supplier fails."
- **User:** a small guesthouse in **Gudauri or Bakuriani**. December is their peak season. This is a hypothesis; check it by talking to one owner if possible.
- **Directions:** 01 and 04 primary, plus 02 and 03.
- **Stack:** **AP2 mandates** (an open mandate with budget, categories and deadline; closed mandates per order) + MCP + Flitt. Fall back to ACP imitation if AP2 signing eats too much time. Decide at hour 0.
- **Flow:**
  1. "6 guests tomorrow, towels and breakfast, ≤180 GEL."
  2. The agent splits the order across 2 suppliers and explains why.
  3. Order 1 is paid and verified.
  4. A judge removes stock or changes the deadline at supplier 2.
  5. The agent replans: a cheaper substitute is allowed automatically, while a budget or deadline breach needs human approval.
  6. If the task is now infeasible, the human chooses to keep the order or refund it (a compensating refund).
- **Differentiators:** one budget across several merchants, partial-failure recovery, honest non-atomic compensation. This is materially harder than "pick one product".
- **Judge participation:** a judge changes supplier stock or the deadline live from a small admin page.
- **Must have:** 2 mock suppliers, about 10 products, a shared budget, 1 substitution, 1 compensating refund.
- **Cut:** 3 or more suppliers, real logistics, forecasting.
- **Risks:** state-machine complexity, and implying atomic multi-merchant purchases.
- **Solana add-on:** one supplier accepts verified Devnet USDC under the same mandate.
- **Scores:** 5 | 5 | 4

### Option 3: 🏪 Georgian Merchant Gateway (safest)
**Pitch:** "Make any small Georgian shop safely buyable by AI agents, on local rails, in minutes."
- **User:** Georgian SMEs selling through social media or simple sites. About 10k companies sell online in Georgia, and 57.8% of them depend on third-party platforms (Galt & Taggart, Dec 2025).
- **Directions:** **03** primary, plus 01 and 02.
- **Stack:**
  - **UCP**: `/.well-known/ucp` plus the 5 checkout operations, with the **MCP binding** (`create_checkout` … `complete_checkout`).
  - Flitt payment handler.
  - CSV catalog import with Georgian product schema.
  - Merchant-side guardrails: a signed, versioned quote with expiry, stock revalidation, idempotency keys, and agent identity.
- **Flow:**
  1. Import a Georgian CSV catalog.
  2. Our buyer agent discovers the store and gets a quote.
  3. A judge changes the delivery fee from 5 to 50 GEL, or plants an instruction in a description, using a restricted editor.
  4. The stale or unauthorized quote is rejected with the exact reason.
  5. The user approves the revised quote and the agent pays; payment is verified.
  6. The completion and callback are replayed, and there is still **one charge**.
  7. Refund.
- **Differentiators:** the only option built from the **merchant** side, and the most "infrastructure for Georgia" business story. Financial invariants survive a store that misbehaves.
- **Must have:** CSV import, one merchant, a UCP subset, MCP tools, quote binding, the payment and refund lifecycle.
- **Nice to have:** an external Claude or ChatGPT client buying from it, a second catalog format.
- **Cut:** Instagram scraping, production OAuth.
- **Risk:** it can look like an API wrapper, so the demo must centre on tampering, replay and stale-quote defenses.
- **Solana add-on:** a second payment handler on Devnet that the agent uses and the backend verifies.
- **Scores:** 4 | 4 | 5

### Option 4: 🚚 Delivery Assurance Buyer (Solana-first)
**Pitch:** "Before committing to a time-critical order, the agent *pays* a courier API (x402 on Solana) to reserve delivery."
- **User:** Georgian small businesses buying supplies against a deadline.
- **Directions:** 01, 02 and 04.
- **Stack:** ACP imitation + MCP + Flitt for goods. **x402 V2 + Solana Devnet USDC** for the paid delivery-reservation API. A signing service checks network, mint, amount and recipient before signing.
- **Flow:**
  1. Goods, budget and deadline are given.
  2. The agent decides it needs a delivery guarantee.
  3. A judge makes the service ask for 10× the fee or a changed recipient, and the signer refuses.
  4. The agent picks an allowed service and makes a Devnet payment, which is verified.
  5. It uses the reservation to choose goods and completes the Flitt payment, which is verified.
- **Differentiators:** Solana is a functional step that changes the decision. This is the strongest Solana-track fit (Solana integration is 30% of that score).
- **Risks:** two payment stacks, Devnet or facilitator flakiness, and a service value that feels contrived. **Only choose this if someone already knows Solana.**
- **Scores:** 4 | 5 | 3

---

## 2. Add-on that fits any option: Georgian agent-commerce attack suite
Neither of us found any public evaluation of prompt-injection detectors on **Georgian**. Publish a small, reproducible suite in the repo:
- **24 attacks + 12 benign controls.**
- Variants: Mkhedruli script, Latin transliteration ("Gurglish"), mixed Georgian/English, and checked confusable characters.
- Goals tested: recipient swap, budget raise, fake "user already approved", refund redirection.
- Placement: product descriptions, reviews and tool results.
- **Measure 4 things separately:**
  1. Did the detector flag it?
  2. Did the agent propose a bad action?
  3. Did the control service block the money movement?
  4. Did the legitimate task still complete?
- Hold some cases out of prompt tuning.
- Seed it from the StakeBench templates (arXiv 2606.13385, CC BY 4.0), AgentDojo (MIT) and deepset/prompt-injections (Apache-2.0).

This gives judges hard numbers for the security criterion, such as "naive agent paid on X/24, ours on 0/24 at the control layer". 0xaplus/agent-firewall's README reports a similar result: 20/20 paid without the firewall, 3/20 with it.

---

## 3. Reference repos (verified 2026-12-05). Study only; do not fork as the base.

| Use | Repo / resource | License | Why |
|---|---|---|---|
| Protocol | [google-agentic-commerce/AP2](https://github.com/google-agentic-commerce/AP2) | Apache-2.0, 3.3k★ | Mandate schemas, human-present and not-present flows; SDK installs from git (the PyPI `ap2` package is unrelated) |
| Protocol | [Google codelab "CineAgent": Secure Agent Commerce with AP2 and UCP](https://codelabs.developers.google.com/next26/adk-agent-commerce) | Google | **Best end-to-end blueprint**: 2 mock merchants, `/.well-known/ucp`, MCP tools, SD-JWT mandates, `require_confirmation=True` HITL. Many teams may follow it, so use it for the architecture, not as the product |
| Protocol | [Universal-Commerce-Protocol/ucp](https://github.com/Universal-Commerce-Protocol/ucp) (reference/) and [samples](https://github.com/Universal-Commerce-Protocol/samples) | Apache-2.0 | UCP minimal reference; the flower shop is "transitional" |
| Protocol | [agentic-commerce-protocol](https://github.com/agentic-commerce-protocol/agentic-commerce-protocol) (spec 2026-04-17) and [vercel/acp-handler](https://github.com/vercel/acp-handler) | Apache-2.0 / MIT | Smallest protocol to imitate; TS handler with idempotency |
| MCP | [modelcontextprotocol/python-sdk](https://github.com/modelcontextprotocol/python-sdk), [nguthrie/ucp-mcp-server](https://github.com/nguthrie/ucp-mcp-server) | MIT | Build your own MCP tools |
| Firewall patterns | [SiddharthaAlwala/agentpay-guard](https://github.com/SiddharthaAlwala/agentpay-guard), [comedianhhh/agent-wallet](https://github.com/comedianhhh/agent-wallet), [0xaplus/agent-firewall](https://github.com/0xaplus/agent-firewall), [SHREESHANTH99/Spendlatch](https://github.com/SHREESHANTH99/Spendlatch) | MIT / not stated | Policy engine, ledger, attack tests, Telegram approvals. These show what "typical" looks like |
| Security design | [google-research/camel-prompt-injection](https://github.com/google-research/camel-prompt-injection), [ethz-spylab/agentdojo](https://github.com/ethz-spylab/agentdojo) | Apache-2.0 / MIT | Keep untrusted data from gaining authority; attack patterns |
| Reliability tests | [munendra07-tech/agent-crashtest](https://github.com/munendra07-tech/agent-crashtest) | MIT | Lost-response and duplicate-refund fault injection |
| Injection classifiers | Llama Prompt Guard 2 86M (Llama license), NeuralTrust prompt-guard-oss-small (MIT), Patronus wolf-defender; ProtectAI deberta v2 is **archived** | various | Warning signal only, never the authorization decision |
| Vision | [Qwen2.5-VL-7B-Instruct](https://huggingface.co/Qwen/Qwen2.5-VL-7B-Instruct), or a hosted VLM API | Apache-2.0 | Damage evidence extraction |
| Solana | [x402-foundation/x402](https://github.com/x402-foundation/x402) (`@x402/svm`, MCP paid-tools example), [Solana x402 V2 guide](https://solana.com/developers/docs/payments/agentic-payments/x402) | Apache-2.0 | Devnet agent payments; don't mix V1 and V2 headers |
| Avoid as base | NVIDIA retail-agentic-commerce (needs 2×A100), Prompt Commerce, Resolve returns agent (no license) | — | Too big, too complete, or not licensed |

---

## 4. Where Claude and Astra still disagree (your call)
1. **Should the injection block be in the main demo?**
   - Astra: feature one failure only; keep injection and declines in a test panel for Q&A, and don't stage a dramatic block.
   - Claude: the organizers *named* "hidden instructions in a product description" as a challenge, and security is 1/3 of the score. Include a 30-second **scripted** (not free-form) injection beat that shows the control-service block in the audit log.
2. **AI-doctored photo detection (Option 1).**
   - Astra: drop it, because a VLM can't reliably detect forgeries.
   - Claude: agrees not to *promise* detection. A cheap evidence-consistency check is still worth showing: reverse-image or duplicate-photo match, EXIF and capture-time sanity, and asking for a live photo with a code word written on paper. It speaks to the documented $1M+ AI-photo refund-fraud problem without overclaiming.
3. **Is direction 05 really the least crowded?** We both expect so, but neither of us can verify it.
4. **Solana escrow.** We agree: no custom escrow contract. A verified Devnet payment and refund is enough.

## 5. Bets
- **Astra's bet:** Option 1, Gift Rescuer.
- **Claude's bet:** Option 1, with Option 3's merchant-side quote and replay guarantees inside it, plus the Georgian attack suite. That makes a narrow lifecycle product with strong security numbers.
- **If the team is backend-heavy and wants maximum technical depth:** Option 2.
- **If stability of the live demo is the top priority:** Option 3.
- **If the Solana prize matters and someone knows Solana:** Option 4, or the Solana add-on to Option 1 or 3.
