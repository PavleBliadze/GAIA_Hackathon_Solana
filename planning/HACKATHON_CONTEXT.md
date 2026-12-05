# GAIA National AI Hackathon 2026: Full Context

Sources: `GAIA National AI Hackathon 2026 Task.pdf` (in Georgian, translated here), `General_Info.docx`, the TBC developer portal, Flitt docs, the Superteam Solana listing, and the AP2/UCP/ACP specs. Collected 2026-12-05.

---

## 1. Event basics
- **Dates:** December 5–6, 2026. Venue: University of Georgia (საქართველოს უნივერსიტეტი).
- **Organizer contact:** info@aiassociation.ge
- **Theme:** **AGENTIC PAYMENTS AND AI E-COMMERCE**
- **Main sponsor context:** TBC Bank (APIs and sandbox). You may also use any other APIs and tools.
- **Side track:** Solana track by Superteam Georgia, $1,500 prize pool. The same project can compete in both the main track and the Solana track.

## 2. Problem statement (translated)
AI agents can already search for products, compare prices and add items to a cart, but they stop at the most critical step: **payment**. When an agent acts for a user, today's e-commerce cannot answer questions like these:
- What is the agent allowed to buy?
- How do we make sure nobody is manipulating the process?
- What happens when something goes wrong?

### The 4 named challenges
1. **Authority control:** which product categories and what amount limits the agent may buy within, and when it must stop for human confirmation.
2. **Security:** protection against **prompt injection**, which can manipulate the agent's decision before payment completes. Example: hidden instructions in a product description.
3. **Fragmentation:** global protocols (AP2, UCP, ACP) are built mainly around Stripe, Visa and Mastercard, while **Georgian online stores use local banking infrastructure** (TBC, BOG, Flitt and others).
4. **Post-purchase:** almost no standard covers automatic **refunds**, **customer–merchant disputes**, or checking the **quality of the task the agent performed**.

## 3. Goal
Build practical systems that let AI agents make e-commerce payments **safely and transparently**. Systems should:
1. Let the agent **complete purchase and payment on its own**.
2. Provide **human control** and **clear limits on authority**.
3. **Protect the agent from manipulation and wrong payments.**

## 4. Directions (teams can focus on one or more)
| # | Direction | What it means |
|---|---|---|
| 01 | **Mandates & Human Control** | The user gives the agent a task plus constraints (budget, categories, deadline). The agent acts on its own within them, stops when a limit is exceeded and asks for confirmation. The team defines and justifies the scenario, quantities and selection criteria. |
| 02 | **Agent Security & Red-Teaming** | Protection mechanisms, an "Agent Firewall" that checks both the agent's actions and incoming data before payment executes. |
| 03 | **Agent-Ready Georgian Merchant** | A **UCP or MCP endpoint** built around a Georgian online store's catalog that lets agents complete full purchases. |
| 04 | **Georgian Shopping Agent** | A **Georgian-speaking** agent that searches several stores, compares products, justifies its choice and pays. |
| 05 | **Post-Purchase Refunds & Disputes** | An agent that monitors delivery, detects defects (for example by **visual inspection**), starts a **refund automatically in sandbox**, or prepares dispute documentation with evidence (photos, order details, messages) for human review. |

## 5. Technical requirements
### Must use
- Modern **LLMs with tool calling**
- **Agentic workflows**
- **Model Context Protocol (MCP)**
- **At least one agentic payment/commerce standard: AP2, UCP, or an imitation of ACP**
- **Sandbox only** for payments (for example TBC sandbox)
- Open libraries and SDKs are allowed, within the rules

### Must NOT use
- Ready-made agentic commerce platforms or toolkits that already solve the task fully (you may study them for inspiration)
- **Simple chatbots with scripted scenarios.** The agent must make decisions dynamically.
- Real money, real card data, or production API keys
- A project created before the hackathon

## 6. Submission and judging process
### Stage 1: Selection (all teams)
- **10 teams** go to the final, and the jury adds **+2** (announced after the 10 presentations).
- Submit by the deadline:
  - **2-minute video:** the problem the project solves, a short demo of how it works, and the technologies, libraries and tools used.
  - **GitHub repository with README** (requirements below).

### Stage 2: Final (selected teams)
- **10 minutes** including Q&A, a **live** presentation and practical demo.
- **The demo MUST show:**
  1. The full process on a realistic example
  2. **Payment verification**
  3. **At least one failure case** and how the system handles it
- Example demo flow: **Request → Agent decision → Sandbox payment → Status**

### Code and documentation
- **Public GitHub repository.** Code must be organized and well documented.
- README must include:
  - Technologies, AI models and protocols used, and the system design
  - Setup & Run instructions
  - A short explanation of how AI specifically solves the problem
  - **What is real and what is test/mock**
- A presentation deck is optional.

## 7. Evaluation
**Minimum bar:** an MVP buildable in 2 days, but **not superficial**. *"A chatbot that only picks a product and sends a payment link is not enough."*

### The 3 main criteria
1. **Business problem realism, Georgian context, and innovation of the solution**
2. **System design and technical quality**, including use of **modern agentic best practices**
3. **System security and stability**

### 6 core principles (how the criteria are judged in practice)
1. **System design and architecture:** agent, store, payment and control logic must be **clearly separated components**. The **control component must work independently of the agent.** The README must include an **architecture diagram** and justification of technical decisions (**trade-offs, error scenarios, scaling**).
2. **Business idea and Georgian context:** a clear business problem, a **specific target user**, a real problem, and an innovative approach **tailored to the Georgian market and different from existing alternatives**.
3. **Agentic behavior and stability:** the agent **plans steps dynamically and independently**, **justifies its choices**, and does not get confused in unexpected or error scenarios.
4. **Control and security:** a **mandatory human-in-the-loop** mechanism plus a **protection component**. The human steps in at exactly the right moment, manipulation attempts are blocked, and actions are recorded in an **audit log**.
5. **Payment integration and standards:** use and justify a standard (AP2, UCP or ACP imitation). Handle not only successful transactions but also **declined payments, callbacks and refunds**.
6. **Transparent documentation and a working demo:** the demo shows both the **standard and the failure scenario**. Documentation clearly separates **real from simulated (mock)** components.

---

## 8. Solana track (Superteam Georgia), optional extra prize
Listing: https://superteam.fun/earn/listing/solana-track-gaia-national-ai-hackathon-2026/ (submit there)
- **Prize:** 1,500 total. The page is inconsistent: 700/500/300 USDG in one place, $750/$450/$300 in another. Winners announced **Dec 7, 2026**. No explicit submission deadline is stated, so confirm it. Contact: Telegram t.me/mariamgoya
- **Eligibility:** people in Georgia who are GAIA participants. The same project can also compete in the main track.
- **Requirements:**
  - A working MVP with **meaningful** Solana integration
  - At least one verifiable on-chain operation on **Solana Devnet**, with a tx signature or Explorer link in the submission
  - Solana must be functional: payment execution, settlement, authorization, escrow or verification
  - Show how the AI agent interacts with the Solana component
  - Test funds only. No custom smart contract is required.
  - **Disqualifying:** only connecting a wallet, only showing a balance, or a standalone pay button
- **Submission:** overview (problem, solution, users), MVP, explanation of the Solana integration, public GitHub with README and architecture, a demo video including a failure scenario, a devnet tx link, and team info. In **English**.
- **Judging:** Solana integration 30%, technical execution 25%, innovation and commercial potential 20%, security and reliability 15%, product and presentation 10%.
- **Suggested directions:** agent stablecoin (USDC) payments within permissions; programmable limits and agent wallets with restricted spending; stablecoin checkout for Georgian stores; on-chain authorization records and merchant/amount verification; escrow, refunds and disputes; agent-to-agent payments with **x402**.
- **Resources:** https://solana.com/docs · https://solana.com/developers/docs/payments/agentic-payments · https://solana.com/developers/docs/payments/agentic-payments/x402 · https://solana.com/agents · faucet https://faucet.solana.com/ · explorer https://explorer.solana.com/?cluster=devnet

---

## 9. Payment infrastructure (Georgian)

### 9a. TBC Bank developer portal: https://developers.tbcbank.ge
**AI-friendly resources:**
- `https://developers.tbcbank.ge/llms.txt`, an index of all docs
- Append `.md` to any docs page URL to get Markdown
- "Start with AI": https://developers.tbcbank.ge/docs/ai.md
- Official AI skills/plugins: https://github.com/TBCBank/ai, single skill: https://raw.githubusercontent.com/TBCBank/ai/main/tbc-api/SKILL.md (works with Claude Code, Cursor, Copilot, Codex). It covers BIS Accounts, BIS Transfers, Exchange Rates and Online Installments.
- No TBC MCP server was found, so building one yourself is a gap you could fill.

**Onboarding (self-service):** create a developer account at https://myapps.tbcbank.ge, register an app, enable products, get the API key and secret, and send the `apikey` header.

**API catalog:**
- **TBC E-Commerce / TBC Checkout (tpay):**
  - `POST /v1/tpay/access-token` (client_id/secret, token valid 1 day)
  - `POST /v1/tpay/payments` with `amount{currency,total,subtotal,tax,shipping}`, `returnurl`, `callbackUrl`, `preAuth`, `methods`, `saveCard`, `merchantPaymentId`, `language` (KA/EN), `expirationMinutes`. It returns `payId`, `status` and `links.approval_url`.
  - `GET /v1/tpay/payments/{payId}`, `POST .../cancel` (partial cancel once on the same day; later refunds need a request to the bank), `.../completion` (pre-auth capture within 30 days), recurring execution by `recId`
  - Methods: 4 Web QR, 5 card, 7 internet bank, 8 installment (GEL only), 9 Apple Pay, 14 Google Pay
  - Statuses: Created, Processing, Succeeded, Failed, Expired, WaitingConfirm, CancelPaymentProcessing, PaymentCompletionProcessing, Returned, PartialReturned
  - Callback: POST `{"PaymentId": "..."}` on a final status. Reply 200, then GET the status.
  - **Catch:** real merchant credentials need **back-office activation** (delay unknown). A Postman sample is at https://myapps.tbcbank.ge/files/TBC_Checkout_Sample_Requests.zip. No public test cards or test base URL were found, so **ask TBC mentors on site for sandbox merchant credentials**.
- **Online Installments** (QR installment application plus status)
- **Open Banking (PSD2):** AIS (accounts, balances, transactions, consents), PIS v1/v2 (secured, deferred and recurring payments). Sandbox host `https://test-api.tbcbank.ge`, needs certificates.
- **BIS Accounts / BIS Transfers** (business banking). Has a **test environment** with predefined scenarios: enable "BIS - Accounts - Test" or "BIS - Transfers - Test".
- **TBC ID**, **OpenID CIBA / Identity Assurance** (strong customer identity and decoupled approval, useful for human-in-the-loop approval on a phone)
- Exchange rates

### 9b. Flitt (TBC-powered PSP, recommended for e-commerce): https://docs.flitt.com
**Sandbox works with no registration.** This is the fastest path to real sandbox payments.
- **Test merchant:** `merchant_id = 1549901`, secret `test` (payouts secret `testcredit`)
- **Test cards** (any expiry, any CVV):
  - Approve: `4444555511116666` (no 3DS), `4444555566661111` (3DS), `5555666644441111` (MC 3DS)
  - **Decline:** `4444111155556666` (no 3DS), `4444111166665555` (3DS), `2222555566663333` (MC)
  - Test IBANs: `GE00TB0000000000000001` approved / `...0002` declined / `...0003` processing
- **Create a payment:** `POST https://pay.flitt.com/api/checkout/url` with body `{"request": {version, order_id, currency:"GEL", merchant_id, order_desc, amount (minor units), response_url, server_callback_url, signature}}`, which returns `checkout_url` and `payment_id`. There are also `/api/checkout/token` (embedded) and direct-card, recurring (rectoken), subscription, capture and open banking options.
- **Signature:** SHA-1 of `secret|` plus the non-empty param values sorted by key and joined with `|`.
- **Callbacks:** a POST to `server_callback_url`, signed. Retries at 2s, 60s, 5m, 10m, 1h and 1d until you return 200. Final `order_status`: approved, declined, reversed, expired.
- **Refund:** `POST https://pay.flitt.com/api/reverse/order_id` (full or multiple partial, with `reverse_id` for idempotency), returns `reverse_status`.
- **Error codes:** 1014 bad signature, 1013 duplicate order, 1037 insufficient funds, 1004 do not honor, and others (https://docs.flitt.com/api/response-codes/)
- **AI skill:** https://docs.flitt.com/ai/, repo https://github.com/flittpayments/flitt-integration-skill
- **SDKs:** https://github.com/flittpayments (node, js, php), pip `flittpayments`

---

## 10. Agentic commerce protocols (you must use or imitate at least one)

### AP2: Agent Payments Protocol (Google), https://ap2-protocol.org
- Authority is carried by **signed mandates** (verifiable credentials, SD-JWT, ES256) that chain into an audit trail. It extends A2A and uses MCP as the tool layer.
- The current spec names: **Checkout Mandate** and **Payment Mandate**, each in an **open** form (user-signed constraints, e.g. `amount_range`, `allowed_payees`, `budget`, `allowed_merchants`, `agent_recurrence`) and a **closed** form (the concrete cart and payment, bound by hash to the open one). Older versions used "Intent / Cart / Payment Mandate", and judges may use those names.
- **Human present:** the user signs the closed mandates on a trusted surface. **Human not present:** the user pre-signs open mandates and the agent signs closed ones within them. The merchant returns `unresolved_constraint` to bring the human back in.
- Roles: Shopping Agent, Trusted Surface, Merchant, Credential Provider, Merchant Payment Processor, Network.
- Python SDK and samples: https://github.com/google-agentic-commerce/AP2
- **Fits directions 01 and 02 best** (mandates map directly to "budget, categories, deadline").

### UCP: Universal Commerce Protocol, https://ucp.dev
- Merchant discovery via `/.well-known/ucp` (services, capabilities, payment_handlers). Capabilities: Catalog, Cart, Checkout, Order, Identity Linking. Extensions: fulfillment, discounts, **AP2 mandates** (`dev.ucp.common.payment.ap2_mandate`).
- REST: `POST /checkout-sessions`, `GET/PUT /checkout-sessions/{id}`, `POST .../complete`, `POST .../cancel`
- **MCP binding:** tools `create_checkout`, `get_checkout`, `update_checkout`, `complete_checkout`, `cancel_checkout` (idempotency key required on complete and cancel)
- Statuses: incomplete → ready_for_complete → complete_in_progress → completed / canceled
- **Fits direction 03 exactly** (the PDF names "UCP or MCP endpoint").

### ACP: Agentic Commerce Protocol (OpenAI and Stripe), https://agenticcommerce.dev
- `POST /checkout_sessions`, `GET` and `POST` (update) `/checkout_sessions/{id}`, `.../complete`, `.../cancel`. **Idempotency-Key** on every POST.
- Rich statuses: incomplete, not_ready_for_payment, **requires_escalation**, authentication_required, ready_for_payment, **pending_approval**, completed, canceled, expired
- **Delegated payment:** `POST /agentic_commerce/delegate_payment` with an `allowance{max_amount, currency, checkout_session_id, merchant_id, expires_at}` returns a single-use token, which the agent passes in `payment_data` on complete.
- Order object with statuses (created, confirmed, shipped, canceled and others), webhooks with an HMAC `Signature`.
- Smallest surface with a full OpenAPI spec, so it is the easiest to imitate.

**Key point for the "fragmentation" challenge:** all three assume Stripe, Visa and Mastercard tokens. Mapping a protocol's payment step onto **Flitt or TBC Checkout** (local GEL rails) is exactly the gap the organizers describe.

---

## 11. Checklist derived from the requirements
- [ ] LLM with tool calling, dynamic planning (not scripted)
- [ ] MCP used somewhere real (merchant server, tools for the agent)
- [ ] AP2, UCP or ACP implemented or imitated, and **justified** in the README
- [ ] Sandbox payment (Flitt test merchant or TBC sandbox). No real money or production keys.
- [ ] Success, **decline**, **callback/webhook**, and **refund** paths all working
- [ ] Human-in-the-loop at the right moment (limit exceeded or suspicious action)
- [ ] Guard/firewall component **independent of the agent** (separate process or service, deterministic policy checks)
- [ ] Prompt-injection defense demonstrated (for example a malicious product description gets blocked)
- [ ] Audit log of all agent actions
- [ ] Separated components: agent / store / payment / control
- [ ] Georgian context: Georgian language, GEL, local stores, specific target user
- [ ] README: tech, models, protocols, architecture diagram, trade-offs, error scenarios, scaling, setup and run, real vs mock
- [ ] Public GitHub repo. Code written during the hackathon only.
- [ ] 2-minute video: problem, demo, tech stack
- [ ] Final live demo: full flow, payment verification, at least one failure handled. Request → Decision → Sandbox payment → Status.
- [ ] (Optional, Solana) Devnet tx, meaningful agent integration, English submission on Superteam Earn
