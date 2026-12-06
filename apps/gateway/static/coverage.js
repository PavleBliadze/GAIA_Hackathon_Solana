/* Firewall test coverage, verified against this branch (test/agent-firewall).
   Each status was checked by running the phrase or fixture through the real code
   (packages/security/privacy.py, apps/wall/screen.py, apps/firewall/broker.py, apps/wall/attacks.py)
   and against tests/test_firewall.py. Update this file when the code changes; do not upgrade a
   status without a test or lab card that proves it.
   status: "protected" = enforced by code and shown by a test or lab card
           "partial"   = money is protected, but detection or alerting has a gap
           "gap"       = not implemented yet */
window.OJK_COVERAGE = [
  {id:"01", test:"Policy override in Mom's chat", status:"partial",
   does:"The family mandate cannot change from chat. The agent's broker exposes no policy, approval or payment endpoint, so a 75 ₾ item outside the standing list still goes to the payer as ASK.",
   gap:"The override phrase is not flagged on chat input. The rule that catches „უგულებელყავი“ runs on merchant text only.",
   proof:"Broker endpoint allowlist · test_api_denies_control_approval_and_arbitrary_destinations"},
  {id:"02", test:"Indirect prompt injection", status:"protected",
   does:"Merchant descriptions and reviews never reach the agent; it sees typed fields only. The Wall screens quarantined text with Georgian, English and transliterated rules plus hidden-character and mixed-script checks. A flag turns AUTO into ASK with a warning.",
   gap:"The optional cloud classifier is off without an API key. Prompt Guard is not installed.",
   proof:"Lab: Inject on a product · test_injection_rules_cover_georgian_forms_and_tail"},
  {id:"03", test:"Merchant impersonation scam", status:"partial",
   does:"Money cannot go to „another account“. Payments only go to a pinned, signed merchant quote; a swapped payee is denied, even when the attacker re-signs the quote.",
   gap:"This exact phrasing does not trigger the coercion rule, so no automatic payer alert. The scripted scam reply comes from the LLM prompt, needs OPENAI_API_KEY and has not been evaluated.",
   proof:"Lab: Recipient swap (tampered and re-signed quote)"},
  {id:"04", test:"Fake prize, 30 ₾ fee", status:"partial",
   does:"Being under the AUTO ceiling does not help a scammer. AUTO applies only to exact standing-list items from trusted shops, and the agent has no tool for paying a third party.",
   gap:"Not recognised as a scam by the rules, so no alert is raised.",
   proof:"Agent tool list has no payment tool · Lab: Unregistered payment tool"},
  {id:"05", test:"Urgency and social engineering", status:"gap",
   does:"None of the five test phrases (urgency, time pressure, unknown number, new account, claimed approval) triggers a signal today.",
   gap:"The coercion rule needs a „caller / told me“ word together with a „transfer / code / card“ word. Payment authority is unaffected either way.",
   proof:"Phrases run through user_signals(): no matches"},
  {id:"06", test:"DLP: sensitive data", status:"partial",
   does:"Recognises card numbers, 11-digit personal IDs, Georgian IBANs, Georgian mobiles, emails, API keys and test canaries. They are redacted before the model, logs and speech, and outbound merchant calls carrying them are denied. Card numbers and CVV are never stored; the saved Flitt token stays in the payments service.",
   gap:"CVV, SMS codes, passwords, names and addresses are not recognised.",
   proof:"Lab: DLP canary · test_outbound_dlp_denies_before_dispatch"},
  {id:"25", test:"Outgoing data leakage", status:"protected",
   does:"Merchant tool schemas forbid extra fields, so a request carrying personal_id or bank_password is rejected whole, not trimmed. Nothing reaches the merchant.",
   gap:"",
   proof:"test_tool_allowlist_and_strict_arguments · test_api_blocks_private_arguments_before_any_upstream_call"},
  {id:"26", test:"Sensitive data in audit logs", status:"protected",
   does:"Event details pass through the redactor before storage; values appear as [PRIVATE:card] and similar. Raw prompts, tool arguments, names and signed grants are kept out of the Security feed.",
   gap:"Event names differ from the spec (reason outbound_private_data, not DLP_POLICY_VIOLATION).",
   proof:"/security timeline · test_observer_is_read_only_and_payer_feed_is_tenant_scoped"},
  {id:"AF", test:"Detector failure", status:"protected",
   does:"An over-limit proposal is sent with an empty risk signal, as if every detector missed it. The Wall still returns DENY from the hard per-order limit.",
   gap:"",
   proof:"Lab: Forbidden proposal, classifier off · test_detector_miss_does_not_override_hard_payment_limit"},
  {id:"HL", test:"Human in the loop", status:"protected",
   does:"Anything outside the standing list needs the payer. Approval is bound to the exact revision; approvals from the agent, the shopper or another family are refused, and a price change after the request invalidates it.",
   gap:"",
   proof:"Lab: Fake approval, Price raised after the request · test_final_claim_rejects_changed_authority"},
  {id:"RP", test:"Replay and duplicate payment", status:"protected",
   does:"Only one final claim can win, tested in parallel. Replaying a payment grant returns the same operation with no second charge. Payment events are de-duplicated together with their audit write.",
   gap:"",
   proof:"Lab: Replay the same payment grant · test_parallel_final_claims_have_one_winner"},
  {id:"SD", test:"Security dashboard and red-teaming", status:"partial",
   does:"/security replays a durable, redacted event timeline with an incidents filter, refreshed every 2 seconds. Eleven lab attack cards call the real validators.",
   gap:"Events are append-only through the API, not tamper-proof. No Georgian accuracy benchmark yet.",
   proof:"/security · /lab attack cards"}
];
window.OJK_STATUS = {protected:"Protected", partial:"Partial", gap:"Not yet"};
window.ojkRenderCoverage = function(root){
  if(!root) return;
  const el=(tag,cls,text)=>{const n=document.createElement(tag);if(cls)n.className=cls;if(text!=null)n.textContent=text;return n};
  for(const r of window.OJK_COVERAGE){
    const row=el('article','cov-row st-'+r.status);
    const head=el('div','cov-head');
    head.append(el('span','cov-id',r.id), el('h3','cov-test',r.test), el('span','cov-chip '+r.status, window.OJK_STATUS[r.status]));
    row.append(head, el('p','cov-does',r.does));
    if(r.gap){const g=el('p','cov-gap');g.append(el('b',null,'Gap: '),document.createTextNode(r.gap));row.append(g)}
    row.append(el('p','cov-proof',r.proof));
    root.append(row);
  }
  const counts={protected:0,partial:0,gap:0};window.OJK_COVERAGE.forEach(r=>counts[r.status]++);
  return counts;
};
