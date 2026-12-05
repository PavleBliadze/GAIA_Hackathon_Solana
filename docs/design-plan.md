# Design plan (Stage 1)

**Subject.** A Georgian family's purchasing. Nino (72) asks for things in her own words; her son Giorgi approves on his phone; an independent Wall shows exactly why money moved or didn't. The UI must feel calm and trustworthy, like a family notebook, not like a fintech dashboard.

## Palette (5 named colours)
| name | hex | use |
|---|---|---|
| Ink | `#13213C` | text, primary buttons (contrast 15:1 on Paper) |
| Paper | `#F3F5F7` | page background (cool, not cream) |
| Vine | `#1D6A4C` | approve / paid / AUTO (7.0:1 on white) |
| Pomegranate | `#A3283B` | decline / blocked / DENY (7.2:1 on white) |
| Sun | `#F2B233` | the SANDBOX band and "needs attention" only (Ink on Sun ≈ 9:1) |
| Mist | `#E1E8F1` | quiet surfaces: alternatives, check rows |

## Type
One family: **Noto Sans Georgian** (falls back to FiraGO, BPG Arial, Segoe UI and Sylfaen, all of which cover Mkhedruli). No CDN, so system or self-hosted fonts only. Georgian has no case, so emphasis comes from weight and size, never from caps.
- Shopper: body 22px / 1.5, headings 30px bold; amounts are tabular figures at 40px.
- Payer: body 17px, amounts 28px.
- Console: 14px dense rows, with tabular figures but no monospace.

## Layout
```
SHOPPER (tablet, centred column ≤ 720px)          PAYER (phone, single column)
┌──────────── SANDBOX band ────────────┐          ┌──── SANDBOX band ────┐
│ ნინო, გამარჯობა        [ჩემი შეკვეთები] │          │ Approvals (2)  Budget │
│                                       │          │ ┌──────────────────┐ │
│   "ჩაიდანი მინდა, იაფი"  (her words)   │          │ │ Nino: "ჩაიდანი…" │ │
│   ┌──────── one card ─────────┐       │          │ │ [photo] 59 ₾ ✓   │ │
│   │ photo   title             │       │          │ │ alt: 49 ₾ −10 ₾  │ │
│   │ 59.00 ₾  · tomorrow       │       │          │ │ alt: 72 ₾ +13 ₾  │ │
│   │ [ დიახ ] [ შეცვლა ] [გაჩერება]│     │          │ │ why ASK · budget │ │
│   └───────────────────────────┘       │          │ │ [Approve 59 ₾]   │ │
│          ( ●  MIC  120px )            │          │ │ [Approve 49 & suggest]│
│   [ type instead ……………… ] [ send ]     │          │ │ [Decline]        │ │
└───────────────────────────────────────┘          └──────────────────────┘
CONSOLE (laptop): left = live decision feed (each check numbered 1–10, because they ARE a sequence);
right = selected proposal: checks, ledger, operation, provider status.
```
Left-aligned text everywhere; the shopper card is centred as a single object.

## Principles
1. **One thing at a time** for the shopper: one question, one card, three big actions. No hover-only actions, and every target is at least 56px.
2. **The approval card is the memorable element.** Mom's words sit on top, her choice is the main slip, and the alternatives show signed differences (−10 ₾, +1 day). The button names state the amount being authorised.
3. **Truthful status words** (never "bought" before verified payment): *Waiting for approval / Waiting for your acceptance / Bank authentication needed / Payment processing / Paid / Declined / Expired / Status unknown – checking / Cancelled / Refund pending / Refunded*.
4. **Sandbox is impossible to miss.** A striped Sun band is pinned to every screen.
5. Motion only answers actions: a short press feedback and a status-change highlight. `prefers-reduced-motion` removes both.

## Review against generic defaults (what I changed)
- I started with a warm cream background and a serif display face, which is the generic "AI look". I replaced it with cool Paper and a single Georgian sans that renders Mkhedruli well.
- I dropped identical rounded cards everywhere. Only the approval slip and the shopper card are cards; the console uses rows.
- No uppercase eyebrow labels, and no arrows appended to buttons. Buttons say exactly what happens ("Approve 59.00 ₾").
