# Open Hospitality — roadmap and sequencing

Status: **REVISED 2026-09-06.** This revision supersedes the 2026-08-30 gap
analysis (preserved in git history at `5b01df5`). That document asked what
stood between the demo and a hotel that discovers the product, tries it, signs
up, connects its real systems, and pays; everything it verified about the
code's state is carried forward here unchanged. What changes is the sequencing
above that state, driven by the September positioning analysis at
[`reference/competitive-positioning-2026-09.md`](reference/competitive-positioning-2026-09.md).

## Relationship to `.github/roadmap.yml`

[`.github/roadmap.yml`](../.github/roadmap.yml) stays the **single source of
truth** the triage bot dedups feature requests against. It is a flat catalogue
of capabilities with stable `OH-<n>` ids. This document is the **ordering over
that catalogue**: what is genuinely missing, which items silently block
others, and what should be built first. Where the two disagree, the yml wins
on *what a capability is*; this doc wins on *what state it is in and when it
should land*. §7 records the deltas applied back to the yml in this revision.

---

## 1. What changed on 2026-09-06

Four decisions, each argued in full in the positioning analysis. Recorded here
because they re-order everything below.

### 1.1 The layer, named — and extended downward

Open Hospitality sits in the layer the industry calls hotel accounting or
back-office software: **the accounting and labor layer between the PMS and the
general ledger**. That has been true since the first USALI mapping shipped.
What is new is the decision to extend downward: OH will carry a
**full-featured general ledger** (OH-27 through OH-30), built in stack-ranked
slices, so an owner with one to ten properties can keep the books in OH,
reconcile them to the bank, and hand their CPA a year-end package — without a
separate ledger product. "Full-featured" is deliberately narrowed to one
industry, one chart of accounts (USALI), and a known set of transaction
sources; the out-of-scope list in §8 is what keeps it from growing by
accretion into a general-purpose ledger.

The reasoning, in short: OH already computes and emits a journal every day
(the QuickBooks push), so the posting model exists and merely lacks a home;
and a multi-property owner's real pain is the books and the operating data
living in different systems. The QuickBooks push stays, as an export *from*
the journal, for owners whose CPA insists.

### 1.2 Two standing decisions are superseded or amended

- **[`reference/build-vs-integrate.md`](reference/build-vs-integrate.md),
  "Bank reconciliation: DON'T BUILD" — superseded.** The verdict rested on
  QuickBooks doing it and on Pillar E5's credential posture. The first is now
  a feature OH provides natively; the second is addressed by the amendment
  below. The rest of that document's verdicts stand (see §8).
- **Pillar E5's bank posture — amended, not reversed.** The property that
  matters is kept: OH never stores an account number, routing number, or
  online-banking credential in a form the server can read, and employee
  direct-deposit details stay sealed client-side per ADR-004. What changes is
  that OH will hold **aggregator access tokens** (Plaid first, Yodlee as a
  second adapter) granting read-only transaction access to *business*
  operating accounts — stored with ADR-005 per-org field encryption like the
  QBO refresh token, revocable from the integrations page, every read written
  to the audit log. A token cannot initiate payment, and the aggregator's own
  consent screen is the credential holder. This needs an ADR before OH-28
  code is written (§6).

### 1.3 Seven PMS integrations, then aggregators

The connectivity target is fixed at **seven integrations**: HotelKey
(including Hilton PEP's emailed pack and BWH's AutoClerk Atlas),
choiceADVANTAGE (built), Oracle OPERA (files built, OHIP next), Sabre SynXis
Property Hub, Marriott FOSSE and its Agilysys Stay successor, Visual Matrix,
and Cloudbeds. Together they reach roughly 60% of US properties and about 80%
of branded ones. Past that, every point of coverage costs a new parser for a
PMS with a few hundred properties — so the independent tail is served through
integration aggregators, not an eighth adapter. Most of the seven deliver by
scheduled email in the same few report shapes already parsed, which is why
the emailed-report intake (OH-23) is on the critical path and why each new
source is a parser plus a mapping dictionary, not a new architecture.

### 1.4 choiceADVANTAGE, not SkyTouch

The source formerly named `SKYTOUCH` in code parses the audit pack that
**choiceADVANTAGE** — Choice's franchise PMS — emails nightly. SkyTouch Hotel
OS is a separate product sold to non-Choice hotels, sharing lineage but not
report shapes, and is *not* built. The in-code identifier, YAML, adapters, and
database rows were renamed to `CHOICEADVANTAGE` alongside OH-20 (migration
`p1a0choice`).

### 1.5 Billing stays early — a deliberate departure

The positioning analysis ranks subscription billing (OH-19) late, in Tier 2.
This revision **rejects that ordering**: OH-19 leads Tier 1. The premise of
this roadmap is still a paying tenant, and billing is what turns a tenant into
revenue; it also forces the open-core boundary decision (§6), which must be
settled *before* the hosted bank connection ships, because the aggregator
contract and its compliance envelope are the natural paid line.

---

## 2. Where we are

Verified against the code through Tier 0 completion, the December 2026 Tier 1/2
accounting & analytics wave, and the 2026-12-19 AI Copilot & Morning Briefing
milestone.

**Shipped:**

- **The engine** — detect → parse → stage → promote, USALI mapping, the
  Summary Operating Statement with drill-through, labor Schedule 14/15,
  per-department analytics, scheduling, the kiosk with enforced punch order,
  payroll orchestration to swappable providers with estimate vs. actual.
- **General ledger posting core (OH-27)** — per-org USALI chart of accounts,
  immutable double-entry journal, fiscal period close/reopen, trial balance and
  balance sheet, `/gl` UI, SOS cutover to journal totals, and QBO push
  exporting from the posted journal (ADR-011).
- **Bank feeds, AR/AP, budgets, and night-audit repository (OH-28, OH-29, OH-8,
  OH-24, shipped 2026-12-06)** — Plaid Transactions bank feed & reconciliation
  (`/bank`, ADR-012; live Plaid production keys await legal entity), city-ledger
  AR and vendor AP bills posted to the GL (`/arap`), versioned baseline annual
  budgets with CSV/XLSX import and variance reporting (`/budgets`), and
  append-only redacted night-audit report storage with sign-off
  (`/daily-reports`).
- **Four PMS sources** — Opera, AutoClerk, choiceADVANTAGE (the bundled
  Standard Audit Pack via `process_pack`), and HotelKey's exported reports
  (OH-31, 2026-09-20: statistics and AR balances promote; financial rows
  stage without posting), through one detection registry.
- **Ingestion-boundary redaction (OH-32)** and **emailed night-audit intake
  (OH-23)** — every authenticated upload and emailed attachment is processed in
  memory with only redacted extracts kept (`retention.py`); Cloudflare Email
  Worker → signed `POST /api/intake/email` with per-property token addresses
  and event log on `/property-config` (live activation follows
  `docs/runbooks/email-intake.md`).
- **Multi-tenancy** — RLS fail-closed as the tenant wall, Keycloak
  Organizations identity, client-side sealed PII (ADR-004), per-org field
  encryption (ADR-005), pinned by a real two-org isolation suite.
- **Property config, core performance, bridge/DSCR, portfolio roll-up, and
  packet exports (OH-6, OH-7, OH-10, OH-11, OH-14)** — room inventory, fiscal
  calendar, self-serve `crm_ref`, occupancy / ADR / RevPAR / TRevPAR / GOPPAR /
  non-labor & total CPOR with comparisons (OH-7 shipped 2026-12-06),
  GOP-to-Net-Income bridge with debt schedule and DSCR covenant tracking
  (`/bridge`, OH-10 shipped 2026-12-06), rooms-weighted multi-property
  portfolio roll-up (`/portfolio`, OH-11 shipped 2026-12-06), and
  JSON/XLSX/PDF/DOCX reporting packet export (`/reports`, OH-14 shipped
  2026-12-06).
- **Notification delivery (OH-26, shipped 2026-12-06)** — per-property
  recipients and channels (`SlackWebhookTransport` + `LocalMockTransport`),
  disclosure-safe digest composition, `/api/notifications`, and `/notifications`
  UI (SMS vendor remains an open decision).
- **AI Owner Copilot & Morning Briefing Radar (OH-21 shipped; OH-9 / OH-12 /
  OH-15 in progress, 2026-12-19)** — Ask Open Hospitality conversational
  copilot (`/api/ai/ask`, `/api/ai/status`, `⌘K` drawer) with swappable
  `LLMProvider` (live Gemini via Secret Manager + deterministic fallback),
  server-side numeric grounding verifier, ADR-006 disclosure enforcement, and a
  deterministic Morning Briefing & Anomaly Radar (`/api/ai/briefing` and
  Dashboard card) covering 30-day KPI outliers, WoW swings, reconciliation
  discrepancies, labor OT/unpriced hours, CRM group demand surges, DSCR
  covenant headroom, and accounting hygiene.
- **Productization** — the marketing site (OH-16), the anonymous `/try`
  preview, invite-gated signup, the onboarding open-items checklist (OH-18),
  per-tenant integration config with the `/integrations` page (OH-17), the
  per-org USALI mapping editor with global-base overrides and explicit
  open-period re-apply (OH-20, ADR-013, bundled with the `SKYTOUCH` →
  `CHOICEADVANTAGE` rename), and self-serve Stripe subscription billing (OH-19,
  shipped 2026-12-21: migration `x1a0billing`, `BillingProvider` port over
  Stripe REST v1 + `LocalMockBillingProvider`, 30-day free-trial card-on-file
  signup handoff, automatic per-property seat sync, HMAC-verified webhooks,
  checklist probe, and `/billing` UI).

**Open, carried forward into Tier 1:**

- **Emailed intake activation** — OH-23 is shipped in code, but the eight-step
  Cloudflare + Secret Manager setup in `docs/runbooks/email-intake.md` has not
  yet been executed in production.
- **The invite gate** is a flag lifted at GA by design, but invite creation is
  a CLI command, so approving a signup means an operator shelling into a
  container. The admin surface around the gate is still missing.
- **SMS alerting & scheduled alert triggers** — Slack/email notification
  delivery shipped as OH-26 (2026-12-06), but SMS vendor selection (§6) and
  scheduled push flash digests (remaining slice of OH-15) are still open.

---

## 3. The spine — sequencing

Ranked by expected contribution to the first cohort of paying tenants, with
dependencies explicit. The general-ledger slices are named G1–G8 in the
positioning analysis; the mapping to roadmap ids is G1 → OH-27, G2 → OH-28,
G3+G4 → OH-29, G5+G6+G7 → OH-30, G8 → the forecasting item in Tier 2.

### Tier 0 — the first feed, the compliance gate, the ledger core

| # | Work | Id | Why here |
|---|---|---|---|
| 1 | **HotelKey integration** — API + event stream where the property grants credentials; a parser for Hilton PEP's emailed audit pack where the API is franchisor-gated. Include settlement-by-payment-type from day one; bank matching (#6) needs it. | OH-31 (shipped), OH-22 | Integration #1 of seven: the largest and fastest-growing brand platform, and the only API-first accounting feed among the brand systems. Credentials are property-initiated and already requested. **File ingestion shipped as OH-31**, a statistics-and-balances source (design D-OH22.6, 2026-09-20): all four HotelKey exports ingest; statistics and AR balances promote; financial rows stage and do not post, and the operating statement says so. Not SOS-backing until the night audit pack arrives; the API/event stream promised above is pending vendor access. |
| 2 | **Ingestion-boundary redaction on the authenticated path** | OH-32 (shipped) | The gate that lets a stranger upload a real audit pack; the first line of every security review. More important, not less, once OH holds bank tokens. **Shipped 2026-09-21, destructive**: uploads never persist; a redacted words extract of the recognized reports is the only copy (design 2026-09-21). It was not the smallest item on the list: the first cut's card masker erased statistics rows and its retained XLSX could not be re-parsed; both are pinned now. |
| 3 | **General ledger posting core** — USALI chart of accounts with per-org extensions, immutable double-entry journal with source links to staged PMS rows and labor facts, fiscal periods with an audited close, trial balance and balance sheet; the operating statement re-pointed at the journal; the QBO push becomes an export from it. | OH-27 | Everything later posts into it, and it is smaller than it sounds: the fiscal calendar, the USALI dictionary, the staged facts, and the journal generator already exist. Needs the GL posting-model ADR first (§6). **Backend, the /gl page, and the SOS cutover shipped**: the operating statement's totals now render from the journal (shape C of docs/design/2026-09-07-oh27-sos-cutover-decision.md), with tests/test_gl_parity.py staying in CI as the tripwire. |
| 4 | **Emailed-report intake** — an inbound address per property, detection-registry routed. | OH-23 (shipped) | Four of the seven target PMSs deliver by scheduled email; until this exists, each is a daily manual upload and self-service onboarding is a slogan. #2 shipped (OH-32). **Shipped: Cloudflare Email Worker → signed webhook; per-property token address; sender policy; event log on the property page (design 2026-09-21)**, PR #145. Turning it on is a manual Cloudflare and Secret Manager sequence — `docs/runbooks/email-intake.md` is the procedure (eight numbered setup steps), and nothing in it has been run yet. |

### Tier 1 — a tenant that pays; the books become real; the seven fill in

| # | Work | Id | Why here |
|---|---|---|---|
| 5 | **Subscription billing and the open-core line** | OH-19 (shipped) | Shipped 2026-12-21 (migration `x1a0billing`, `docs/design/2026-12-21-sprint3-4-support-access-and-stripe-billing-design.md`): FORCE-RLS `org_subscription` table, zero-dependency Stripe REST v1 `BillingProvider` + `LocalMockBillingProvider`, 30-day free-trial card-on-file signup handoff with founder promo codes, automatic per-property seat sync, Stripe Customer Portal, HMAC-verified webhook sync, checklist `billing` probe, and `/billing` UI. Self-hosted installs stay free (`USALI_BILLING_PROVIDER=none`). |
| 6 | **Bank feeds and reconciliation** via Plaid, behind a port — daily pulls, matching against PMS settlements, OTA payouts, payroll debits, vendor payments; unmatched queue; reconciliation status per account per period. | OH-28 (shipped in code) | Shipped 2026-12-06 (ADR-012, migration `q1a0bankrec`): `BankFeedProvider` port, Plaid Transactions adapter (`transactions`-only scope), `usali plaid-mock`, encrypted revocable tokens, audited sync, deterministic matcher, derived period reconciliation, and `/bank` UI. Live Plaid production keys still require the legal entity and pilot bank coverage check. |
| 7 | **SynXis Property Hub and Visual Matrix parsers** (integrations #4 and #6). | OH-2 | Both stable, both emailed, together 7–8k US properties — the cheapest coverage per parser once #4 exists. Marriott (#5 of seven) waits for the Agilysys Stay report pack to settle, unless a Marriott owner turns up first. Needs sample packs from real properties. |
| 8 | **Mapping editor** — global base dictionary plus RLS-isolated `org_mapping_override` layer, explicit open-period re-apply respecting closed GL periods, interactive editor in `CoveragePage`, and the `SKYTOUCH` → `CHOICEADVANTAGE` rename. | OH-20 (shipped) | Shipped 2026-12-06 (ADR-013, migrations `p1a0choice` and `p2a0mapovr`). Tenants can confirm `needs-review` base defaults, customize or add franchise-specific codes, reset to default, and explicitly re-apply open periods while closed books remain immutable. |
| 9 | **Receivables and payables, basic** — AR mirrors the PMS city ledger with aging and receipts; AP is a vendor master, USALI-coded bill entry, approvals, void reversals, and payment recording posted directly to the GL, while OCR capture and payment rails stay external. | OH-29 (shipped) | Shipped 2026-12-06 (migration `t1a0arap`): 7 FORCE-RLS tables (`ar_account`, `ar_invoice`, append-only `ar_receipt`, `ap_vendor`, `ap_bill`, `ap_bill_line`, append-only `ap_payment`), `2000 Accounts Payable` + `ar_clearing` GL roles, closed-period-gated double-entry posting, aging buckets, `/api/arap`, and `/arap` UI. |
| 10 | **Budget import and variance** — versioned annual budgets (GL accounts, statistics, labor hours) with a DB-enforced single reporting baseline, CSV/XLSX import, inline draft editing, and Actual vs. Budget variance reporting. | OH-8 (shipped) | Shipped 2026-12-06 (migration `s1a0budget`): FORCE-RLS `budget_version` + `budget_line` tables (`uq_budget_version_one_baseline`), CSV template download, CSV/XLSX `Decimal` import, GL/KPI/labor-hours variance engine (`/api/budgets`), and `/budgets` UI linked from `/sos`. |
| 11 | **Night-audit repository with sign-off** — every recognized report kept as a durable redacted extract, searchable by business date and content, with an append-only sign-off record. | OH-24 (shipped) | Shipped 2026-12-06 (migration `r1a0dailyrep`): FORCE-RLS, append-only `night_audit_report` and `night_audit_report_review` tables (`REVOKE UPDATE, DELETE` from `usali_app`), automatic redaction-boundary persistence across upload/night-audit/email/CLI, `/api/daily-reports`, and `/daily-reports` UI replacing the `Daily Reports (soon)` placeholder. |

### Tier 2 — completing the seven and the ledger; the modern stack

| # | Work | Id | Why here |
|---|---|---|---|
| 12 | **OPERA Cloud via OHIP** (Oracle Cloud Marketplace listing) and the **Cloudbeds API** (integrations #3 and #7). | OH-22 | Opera files already work, so OHIP is an upgrade and a channel listing; Cloudbeds is the independent-segment template. Both benefit from #1 having settled the API-source pattern; both need the legal entity for partner agreements. |
| 13 | **Multi-entity books, fixed assets, and year-end** — entities as first-class with intercompany balances and consolidation; asset register, depreciation, FF&E reserve, loan schedules; occupancy/sales tax liability; a CPA export with an accountant role. | OH-30 | Turns "the books for a hotel" into "the books for a hotel company" and earns the CPA's sign-off to leave a general-purpose ledger. Derived/combined **OH-10** (GOP bridge & DSCR), **OH-11** (portfolio roll-up), and **OH-14** (reporting packet export) shipped 2026-12-06; OH-30 upgrades them with full multi-entity ledger backing and a CPA year-end package. Test the CPA package with real accountants before building the year-end slice. Depends on #3, #6, #9. |
| 14 | **Notification delivery** — per-tenant recipients and channels (Slack first), suppression-aware. | OH-26 (shipped) | Shipped 2026-12-06 (migration `v1a0notify`): transport port (`SlackWebhookTransport`, `LocalMockTransport`), disclosure-safe digests, `/api/notifications`, and `/notifications` UI. SMS vendor selection (§6) and scheduled push triggers for OH-15 remain open. |
| 15 | **Integration marketplace growth** — CRM demand feed, more payroll providers, Yodlee as the second bank adapter. | OH-17 ext. | Each is an adapter behind the existing field-spec pattern and each is a standing maintenance cost: one at a time, mock first, when a real hotel asks. |
| 16 | **Cash forecasting, narrative, chat, anomaly radar** — the 13-week cash forecast from AR, AP, payroll runs, and the bank balance; the performance narrative; the conversational interface; deterministic anomaly & KPI alert radar. | OH-21 (shipped), OH-9 / OH-12 / OH-15 (in progress) | **2026-12-19:** Ask Open Hospitality Copilot (`OH-21`) and the grounded Morning Briefing + Deterministic Anomaly Radar (`OH-9` / `OH-12` / `OH-15` first slice) shipped with computed-only numbers, server-side grounding verification, ADR-006 disclosure enforcement, and Gemini + deterministic fallback. 13-week cash forecasting, scheduled weekly/monthly narrative archives, and dismissible carry-forward anomaly flags remain ahead. |

**Standing work outside the ranking:** observability (OH-3) and CI/CD (OH-4)
remain planned and grow more urgent as tenants become real; neither gates a
specific tier item, so they are scheduled by operational pain rather than
ranked here.

---

## 4. The rename task

**Completed (2026-12-06, bundled with OH-20):** `SKYTOUCH` → `CHOICEADVANTAGE`
landed across all 13 `pms_source` database tables (migration `p1a0choice`),
`mapping/choiceadvantage.yaml`, the adapter modules, fixtures, frontend, and
tests. SkyTouch Hotel OS remains recognized as a separate, unbuilt source.

---

## 5. Readiness items that are not features

Becoming the ledger is a liability shift: when OH is an analytics layer, a
mapping bug is an annoyance; when OH is the books, a posting bug is a
misstatement and a bank-token breach is a regulatory event. The engineering
answer is in OH-27 itself (the immutable journal, the audited close, the audit
log). The business answers move earlier than they otherwise would: the legal
entity (also a prerequisite for Plaid production access and the Oracle and
Cloudbeds partner agreements), the SOC 2 timeline, and cyber insurance.

The other readiness test is the CPA. Owners do not pick their ledger; their
accountant does. The year-end package (in OH-30) exists to answer this, and it
should be tested early: ask real owners' CPAs what package they would need to
accept OH's books *before* the posting core is finished. If the honest answer
is "just give me a QuickBooks file", the QBO export stays first-class for a
long time — which it is designed to be either way.

---

## 6. Open decisions

Each should get a decision doc (or a decision line in an existing one) before
the corresponding build starts:

1. **Pricing basis and the open-core boundary** — what the Apache-2.0 core
   always includes versus what the hosted service charges for. The ledger
   core and the PMS adapters are what make the open core useful; the hosted
   bank connection (aggregator contract, compliance envelope, insurance) is
   the natural paid line. Blocks Tier 1 #5 (OH-19) and must precede #6.
2. **SMS vendor** — required for the verified cell (D-B5) and owner alerting;
   still unchosen. Blocks parts of OH-26.

Settled: **mapping dictionary tenancy** ([`adr/adr-013-mapping-dictionary-tenancy.md`](adr/adr-013-mapping-dictionary-tenancy.md),
Accepted, shipped as OH-20); **GL posting model** ([`adr/adr-011-gl-posting-model.md`](adr/adr-011-gl-posting-model.md),
Accepted, shipped as OH-27); **the Pillar E5 bank-aggregator amendment**
([`adr/adr-012-bank-aggregator-tokens.md`](adr/adr-012-bank-aggregator-tokens.md),
Accepted — production use of OH-28 still requires the legal entity and pilot
bank coverage check recorded there); **redaction is destructive** (raw bytes
never persist, decided 2026-09-21, design
`2026-09-21-ingestion-boundary-redaction-design.md`, shipped as OH-32);
per-tenant secret storage (D-OH17.2, ADR-005 field encryption) — and the
decisions in §1, each recorded in the positioning analysis.

---

## 7. Deltas applied to `.github/roadmap.yml` (2026-09-06)

Recorded here because the reasoning lives in this document and the positioning
analysis, not in the yml.

**Entries added:** OH-23 (emailed night-audit intake), OH-24 (night-audit
repository), OH-26 (notification delivery), OH-27 (GL posting core), OH-28
(bank feeds and reconciliation), OH-29 (receivables and payables), all
`planned`; OH-30 (multi-entity, fixed assets, year-end), `considering`. There
is no OH-25: the id was allocated and retired in the analysis that produced
these entries — its capability was folded into OH-28 — and ids are never
reused.

**Entries edited:**

- **OH-2** — now names its targets (SynXis Property Hub, Marriott
  FOSSE/Agilysys Stay, Visual Matrix, Hilton PEP's emailed pack), corrects
  SkyTouch to choiceADVANTAGE and names SkyTouch Hotel OS as a separate
  unbuilt source. Status `considering` → **`planned`**: two of its targets
  are Tier 1.
- **OH-22** — now names its targets (HotelKey, OPERA Cloud via OHIP,
  Cloudbeds).
- **OH-10, OH-11** — each now references OH-30, which absorbs the first and
  gives the second its accounting meaning.
- The header's "every other id is productization" rule widened to cover the
  GL range.

**Not changed:** every shipped status, and OH-19's `planned` status — its
movement is in this document's ordering, where §8 of the previous revision
said such movements belong.

### 7.1 Deltas applied 2026-09-20

- **OH-31 added, `shipped`** — HotelKey report ingestion, the file-based
  slice PR #136 delivered under the OH-22 id. It gets its own id because
  OH-22's summary promises direct API and event-stream pulls, which #136 did
  not build, and a `shipped` status on that summary would have been false.
  Tier 0 row 1 now cites both ids.
- **OH-22 narrowed and returned to `planned`** — its summary names OH-31 as
  the file-based source and keeps the API, OHIP and Cloudbeds targets. The
  `in-progress` set on 2026-09-20 referred to the slice now carried by
  OH-31; nothing on the direct path has been started, pending vendor access.
- **OH-2 deliberately unchanged** — its sentence that SkyTouch Hotel OS is a
  separate, unbuilt source stands, per §1.4: the built source is
  choiceADVANTAGE's audit pack under the in-code name `SKYTOUCH`.

---

### 7.2 Deltas applied 2026-09-21

- **OH-32 added, `shipped`** — ingestion-boundary redaction, Tier 0 row 2,
  which had no id. Summary in user-facing terms: the original file is never
  kept.
- **OH-24's summary narrowed** to "every recognized report is kept as a
  redacted extract": the gate discards unrecognized pack sections at the
  boundary, so a repository of whole packs is no longer what the roadmap
  promises. A viewer that wants more extends the retention policy section by
  section.
- **OH-23 unchanged** and next: its intake inherits the gate. (Superseded
  later the same day by §7.3, which ships it.)

### 7.3 Deltas applied 2026-09-21 (second revision)

- **OH-23 `planned` → `shipped`** — emailed night-audit intake, Tier 0 row 4.
  A Cloudflare Email Worker signs the raw message and POSTs it to
  `POST /api/intake/email`; a per-property token address resolves the tenant;
  the sender policy reads Cloudflare's `Authentication-Results`; every message
  becomes a row in `email_intake_event`, shown on the property page. Design
  `2026-09-21-oh23-emailed-intake-design.md` (D-OH23.1–9), PR #145. The status is about
  the code, not the mailbox: no Cloudflare zone, secret, or routing rule has
  been created, and `docs/runbooks/email-intake.md` is the procedure that
  remains to be worked through by hand.
- **The tenancy shape is deliberately mixed, and §1.2's two-wall reading
  needs the exception.** `email_intake_event` is `OrgScoped` and carries the
  `org_wall` policy like every other tenant table.
  `property_intake_address` does not: the webhook has to resolve a local part
  to a property before any org is known, so the row cannot sit behind a
  predicate that reads the org variable. It still carries a `NOT NULL`
  `org_id`, and every operator-facing read and write of it filters
  `org_id == tenancy.current_org_id(session)` in the query itself.
  `tests/test_l2_rls_wall.py::test_the_rls_inventory_is_complete_and_forced`
  carries the table in its named exclusion tuple rather than its policy set,
  which is where that choice is written down.
- **The RLS inventory is five hand-maintained lists, not four.** The design
  doc and the plan both said four. The fifth is the exact `ix_<table>_org_id` index
  set in `tests/test_l1_org_wall_migration.py`, which a new tenant table
  changes as surely as `test_models`, `test_l2_rls_wall`, `test_l4_org_grants`
  and `test_migration_on_populated_data` do. The memory note "Adding a tenant
  table: four lists" is one short for the same reason.
- **The frontend type gate in CI was checking nothing.** `frontend/tsconfig.json`
  is solution-style — `files: []` plus project references — so
  `npx tsc --noEmit` type-checked zero files and passed on anything. It is now
  `npx tsc -b --force` in `.github/workflows/ci.yml`. The defect that exposed
  it: an `IntakeOutcome` literal that no union member matched passed
  `--noEmit` and failed `-b`.

### 7.4 Deltas applied 2026-12-19

- **OH-21 `considering` → `shipped`** — Ask Open Hospitality conversational
  copilot (`/api/ai/ask`, `/api/ai/status`, `⌘K` `AskDrawer`), swappable
  `LLMProvider` (live Gemini via Secret Manager + deterministic fallback),
  server-side numeric grounding verifier, and ADR-006 disclosure enforcement
  (`docs/design/2026-12-19-ai-copilot-morning-briefing-ui-pop-design.md`).
- **OH-9, OH-12, OH-15 `considering` → `in-progress`** — grounded Morning
  Briefing (`/api/ai/briefing`, Dashboard Morning Briefing card) and
  deterministic Anomaly & KPI Alert Radar (`anomalies.py`) shipped as the first
  slice; dismissible carry-forward ledger anomaly flags (OH-9), scheduled
  weekly/monthly narrative archives (OH-12), and scheduled push flash digests
  (OH-15) remain ahead. Keeping OH-9 and OH-15 `in-progress` (not `shipped`)
  also honors the marketing site's `featuredEntries()` build guard.
- **Synced `docs/ROADMAP.md` with 2026-12-06 shipped features** — reflected
  `OH-7`, `OH-8`, `OH-10`, `OH-11`, `OH-14`, `OH-24`, `OH-26`, `OH-28`, and
  `OH-29` in §2 ("Where we are") and the Tier 2 table.

### 7.5 Deltas applied 2026-12-21

- **OH-19 `planned` → `shipped`** — Self-serve Stripe subscription billing
  (`docs/design/2026-12-21-sprint3-4-support-access-and-stripe-billing-design.md`):
  FORCE-RLS `org_subscription` table (migration `x1a0billing`), `BillingProvider`
  port (`StripeBillingProvider` over `httpx` + HMAC-SHA256 webhook verification,
  `LocalMockBillingProvider`, `DisabledBillingProvider`), `/api/billing/*`
  endpoints, card-on-file 30-day free-trial signup handoff, automatic
  per-property seat sync on `POST /api/properties`, `billing` onboarding
  checklist probe, PROD deploy Secret Manager wiring, and `/billing` UI.

## 8. Deliberately not building

Kept explicit so the ledger does not become a general-purpose accounting
product by accretion, and the platform does not drift upstream:

- **A PMS, a booking engine, or a front-desk UI.** The brand systems that
  control franchise properties approve a short list of PMSs, and the
  interface burden of a PMS (locks, payments, phones, POS) is a product in
  itself — none of it where OH's value is. For independents on API-first
  platforms, OH connects; it does not replace.
- **AP capture, OCR, and bill-pay rails.** Bought through a connected
  provider; OH owns the coding and the ledger effect.
- **Payroll tax calculation and filing.** The provider's, per the standing
  Pillar C design.
- **Inventory and cost accounting beyond F&B COGS lines, guest invoicing,
  POS, multi-currency.** The QuickBooks-by-accretion risks.
- **An eighth PMS parser before the seven are done.** Aggregators for the
  tail.
