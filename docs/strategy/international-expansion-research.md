# Open Hospitality — International Expansion Deep Research

> **Status:** Living Strategy & Architecture Research Document (Tracked in Git)
> **Last Updated:** 2026-12-30
> **Product Scope:** Open Hospitality (USALI 12th Ed. GL, Operating Statements, PMS Night-Audit Ingestion, AP/AR, Bank Reconciliation, Budgets, DSCR/Portfolio Analytics, STR Benchmarking, AI Copilot, Time-Clock & Scheduling)
> **Target ICP:** Select-service, midscale, boutique, and multi-property hotel operators (**20–250 keys**)
> **Target SaaS Pricing Band:** **$49 (Core Reporting) / $149 (Full Back-Office Pro) / property / month** *(localized $60–$215/mo regional blended ARPU; $0 Apache-2.0 self-hosted)*

---

## Executive Summary

Expanding Open Hospitality beyond the United States unlocks a **$150.54M annual Serviceable Addressable Market (SAM)** across **~88,700 targetable 20–250 key hotels** in 8 major international regions. However, **raw market size and optimal expansion order diverge sharply** due to statutory accounting mandates, real-time government e-invoicing/fiscalization, non-QuickBooks ledger dominance, Open Banking licensing, and strict workplace facial-recognition bans.

### Top 3 Markets: Raw SAM vs. Recommended First-Wave Expansion

| Ranking Lens | #1 Market | #2 Market | #3 Market | Combined SAM |
| :--- | :--- | :--- | :--- | :---: |
| **By Pure Revenue SAM (Raw Size)** | **W. & S. Europe (FR/ES/IT)** — $46.20M | **DACH (DE/AT/CH)** — $29.97M | **Mexico & LATAM** — $18.36M | **$94.53M** |
| **Recommended First 3 Markets (Risk-Adjusted ROI)** | **Canada** — $12.64M SAM ($0.63M 3-Yr SOM mid) | **UK & Ireland** — $16.20M SAM ($0.65M 3-Yr SOM mid) | **Australia & NZ (ANZ)** — $9.80M SAM ($0.39M 3-Yr SOM mid) | **$38.64M** (~$1.67M 3-Yr SOM mid) |

**Why lead with Canada → UK & Ireland → ANZ (with UAE as #4 opportunistic fast-follower and DACH as Wave 2):**
1. **Zero real-time fiscalization gatekeepers:** Launching FR/ES/IT, DACH, or LATAM first requires 4–6 languages plus 6+ incompatible real-time government tax clearance/fiscalization integrations (Factur-X/PDP, VeriFactu, FatturaPA/SdI, GoBD/TSE/DATEV, SAT CFDI 4.0, Brazil NF-e/eSocial) before closing the first $100k ARR.
2. **Highest USALI-12 pull & product reuse:** Canada (~95% US product reuse), UK/Ireland (HOSPA USALI standard + acute 2025–2026 UK National Minimum Wage/NI margin pressure), and ANZ (highest SMB cloud spend — hotels already pay A$330–A$625/mo for Xero + Deputy/Tanda with zero USALI reporting) all run on an English-first foundation (with `fr-CA` sequenced cleanly for Quebec under Bill 96).
3. **Four non-negotiable technical gates before ANY international sale:**
   - **Non-QuickBooks Accounting (`AccountingProvider` protocol + Xero first):** QuickBooks is a minority player in UK, ANZ, DACH, Southern Europe, India, and UAE (and exited France and India). **Xero** is mandatory MVP for UK + ANZ; **DATEV EXTF** is mandatory for DACH; **Zoho Books** unlocks UAE (~40% SME share) and cloud India.
   - **Facial Recognition & Punch-Photo Compliance Gate:** Mandatory or default-on facial recognition time-clocks are **effectively illegal** in the UK (Feb 2024 ICO Enforcement Notice vs. *Serco Leisure*), EU (GDPR Art. 9; CNIL, AEPD, Garante, German § 26 BDSG), and New Zealand (Biometric Processing Privacy Code 2025, grace period ended Aug 2026), and heavily restricted in Australia (*Jeremy Lee v. Superior Wood*) and Quebec (Law 25 / AELFIT 60-day CAI pre-filing). **Even mandatory non-biometric punch photos** (currently hardcoded required in `src/usali/kiosk.py:557-564`) violate German/EU proportionality rules. Open Hospitality must ship **photo-free PIN / RFID / QR / geofenced clock-in** as the global default with biometrics **OFF by default outside the US**.
   - **Open Banking & 3-Layer Payments:** US Plaid (`country_codes: ["US"]`) and US ACH (`routing + checking/savings`) break internationally. Expand via **Plaid (CA/UK/core EU) + Basiq (AU CDR Representative) + Akahu (NZ)** and **Tink / Enable Banking (EU)** (do *not* rely on GoCardless/Nordigen free self-serve, sunsetted in 2025); reconcile regional merchant acquirers (**Adyen, Worldpay, Moneris, Tyro, Planet**); generate zero-license AP bank batch files (`CPA 005`, `BACS`, `.aba`, SEPA `pain.001`); and enable Stripe Local Payment Methods (`acss_debit`, `bacs_debit`, `au_becs_debit`, `sepa_debit`) with Stripe Tax.
   - **Locale-Safe Parsing & Multi-Currency Foundation:** `src/usali/normalize.py:6-43` strips commas and assumes `.` decimal separators — European PMS files (`1.234,56 €`) will crash or silently parse 100× off unless fixed in Phase 0.

---

## Part A — Target International Markets by Revenue Opportunity

### A.1 Sizing Methodology
- **Bottom-Up SAM:** `Targetable 20–250 Key Properties × Realistic Regional ARPU (USD/property/mo) × 12`.
- **Exclusions:** Micro-lodging (<20 keys: B&Bs, family *Pensionen/pousadas*, unorganized guesthouses) and 250+ key institutional/mega-resort flagships locked into corporate SAP/Oracle/Infor ERPs.
- **3-Year SOM:** Risk-adjusted penetration rates (0.5%–6.0% by Year 3) accounting for codebase reuse, USALI demand, incumbent lock-in, language count, and tax/fiscalization engineering lift.

### A.1.1 Pricing Architecture & Unit Economics Alignment
Open Hospitality's public hosted pricing (`https://oh.mandati.ai/pricing`) uses a **2-tier Hosted Cloud structure** alongside the always-free Apache-2.0 open core (`$0 forever` self-hosted):
1. **Core Reporting — `$49 / property / month`** *(30-day free trial, `$0 due today`)*: Low-friction land wedge for operators wanting managed USALI-12 operating statements, emailed night-audit intake, missing-file alerts, STR benchmarking, and Word/PDF/Excel lender packets without migrating their existing GL.
2. **Full Back-Office (Pro) — `$149 / property / month`** *(flagship tier; `$0` setup fees)*: Full hotel back-office — direct PMS API sync (Mews, Cloudbeds, Apaleo), double-entry USALI-12 GL with QuickBooks/Xero/DATEV EXTF Cat 21, Open Banking reconciliation (Plaid, Enable Banking, TrueLayer), AP/AR & zero-license bank batches (BACS, `.aba`, CPA 005, SEPA `pain.001`), multilingual (`EN | ES | FR | DE`) PIN/biometric time clock, portfolio roll-up, and Ask AI Copilot.

**Why 2-tier (`$49` / `$149`) instead of a flat `$39` price:**
- **Backs our SAM/SOM math & healthy unit economics:** Combining the `$49` Core Reporting wedge with the `$149` Pro flagship (localized to `$60` India / `$85` LATAM / `$149–$195` CA·UK·ANZ·DACH / `$215` GCC) directly supports our **$141 weighted blended ARPU**, **$150.54M annual SAM**, and **$3.06M 3-Year SOM**. By contrast, a flat `$39/mo` price would compress global SAM **3.6×** down to **$41.5M** and squeeze gross margins once per-property Open Banking aggregator fees, multi-region cloud hosting, and AI Copilot LLM inference COGS are accounted for.
- **Massive competitive umbrella preserved:** Even at `$149/property/mo` with `$0` setup fees, Open Hospitality still undercuts **M3 (`$475–$650/mo + $7,380 setup`) by ~77%** and **Inn-Flow (`$250–$400+/mo`) by ~50%** — keeping sales velocity high while funding sustainable R&D and enterprise support.

### A.2 Master Ranked Comparison Matrix (All 8 Markets)

*Ranked by **Risk-Adjusted 3-Year SOM & Go-To-Market Readiness**, with **Raw SAM Rank** shown alongside.*

| Risk-Adj. Rank | Market | Total Hotels / Rooms (Cited) | Targetable ICP (20–250 Keys) | Realistic ARPU ($/prop/mo) | Annual SAM (USD) | Raw SAM Rank | Est. 3-Yr SOM (Penetration / ARR) | USALI Adoption | GTM & Reg. Friction |
| :---: | :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **1** | **Canada** | 8,391 hotels / 477,378 rooms | ~5,400 | $195 | **$12.64M** | #5 | 4%–6% (**$0.51M–$0.76M**; mid $0.63M) | **Near Universal** | **Low** *(Med in QC)* |
| **2** | **UK & Ireland** | ~14,150–14,400 sites / ~760k–815k rooms | ~7,500 | $180 | **$16.20M** | #4 | 3%–5% (**$0.49M–$0.81M**; mid $0.65M) | **Very High** | **Low** |
| **3** | **Australia & NZ (ANZ)** | ~5,600–6,700 comm. props / ~419k rooms | ~4,300 | $190 | **$9.80M** | #7 | 3%–5% (**$0.29M–$0.49M**; mid $0.39M) | **High** | **Medium** *(HIGA labor)* |
| **4** | **DACH (DE, AT, CH)** | ~32k–35k hotels/garnis / ~1.27M rooms | ~13,500 | $185 | **$29.97M** | #2 | 1%–2% (**$0.30M–$0.60M**; mid $0.45M) | **Med-High** *(Dual HGB/SKR70)* | **High** |
| **5** | **Middle East / GCC** | ~11,200+ props (UAE/KSA core) / ~490k–500k rooms | ~4,500 | $215 | **$11.61M** | #6 | 1.5%–3% (**$0.17M–$0.35M**; mid $0.26M) | **Universal** *(HMA-mandated)* | **Med-High** *(UAE Med; KSA High)* |
| **6** | **W. & S. Europe (FR/ES/IT)** | ~65,000–66,800 hotels / ~2.61M–2.64M rooms | ~27,500 | $140 | **$46.20M** | #1 | 0.5%–1% (**$0.23M–$0.46M**; mid $0.35M) | **Medium** *(Dual PCG/PGC/OIC)* | **Very High** |
| **7** | **Mexico & LATAM** | ~80,000+ props (MX 27.9k) / ~2.1M+ rooms | ~18,000 | $85 | **$18.36M** | #3 | 0.75%–1.5% (**$0.14M–$0.28M**; mid $0.20M) | **Medium** *(High in MX resorts)* | **High** |
| **8** | **India** | 2,008 branded (196k rms); ~8k–12k org. (~450k rms) | ~8,000 | $60 | **$5.76M** | #8 | 1.5%–3% (**$0.09M–$0.17M**; mid $0.13M) | **Medium** *(Growing in chains)* | **Med-High** |
| — | **Total (8 Markets)** | — | **~88,700** | **$141** *(wtd)* | **$150.54M** | — | **~1,530–1,600 props (~$3.06M mid ARR)** | — | — |

---

### A.3 Regional Deep Dives

#### 1. Canada *(Recommended Expansion Wave #1)*
- **Supply & Targetable ICP:** **8,391 hotel establishments / 477,378 rooms** (Hotel Association of Canada / CBRE / STR); **CAD $37.0B** 2025 sector revenue (Statistics Canada); 66.1% occupancy, ADR CAD $216.10, RevPAR CAD $142.89 (CoStar/STR). Average hotel size is **95 rooms** (126 branded, HLT Advisory), with 62% of 75–99 room hotels branded — an exact match for Open Hospitality's select-service ICP. Targetable 20–250 key ICP (~64%): **~5,400 properties** (~4,300 English Canada + ~1,100 Quebec).
- **WTP & Incumbent Benchmarks:** Mirrors US spend: **QBO Canada** (C$80–C$255/mo) or **Xero Canada** (C$59–C$80/mo) + **7shifts** (US$80–$150/loc/mo) or **Deputy** (C$6–C$12/user/mo). Dedicated hotel back-office incumbents (**Inn-Flow** ~$250–$400+/mo, **Docyt** $299+/mo, **Hotel Investor Apps** $700–$800+/mo, **M3** custom enterprise) leave 1–15 property operators underserved. **Realistic ARPU: $195/property/mo (~C$265/mo).**
- **SAM / 3-Yr SOM:** **$12.64M SAM** | 4%–6% SOM = **$0.51M–$0.76M ARR** (midpoint **$0.63M**, ~270 properties).
- **USALI & Strategic Wedge:** Near-universal USALI-12 across shared North American franchise flags (Marriott, Hilton, IHG, Choice, Wyndham, Best Western) and cross-border ownership groups. Launch **English Canada first (~80% of market)** with ~95% product reuse, then unlock **Quebec (~20%)** once full `fr-CA` localization (Bill 96) and Law 25 biometric controls ship.

#### 2. United Kingdom & Ireland *(Recommended Expansion Wave #2)*
- **Supply & Targetable ICP:**
  - **UK:** ~13,415 registered hotel sites across 10,175 businesses (ONS SIC 55100) and **700,000–750,000 rooms** (STR / Savills / UKHospitality); 79% occupancy across 2024–2025, England ADR £153–£157 (VisitBritain).
  - **Ireland:** **735+ standalone hotels** (57,000+ rooms; ~1,000 hotels & guesthouses via IHF; ~64,700 hotel rooms per Fáilte Ireland; 79.5% national / 82.3% Dublin occupancy).
  - Targetable 20–250 key ICP (~53%): **~7,500 properties** (~6,900 UK + ~600 Ireland).
- **WTP & Incumbent Benchmarks:** SMB/boutique hotels stitch together **Xero UK** (£39–£70/mo) or **QBO UK** (£38–£128/mo) + labor scheduling (**Deputy** £125–£220/mo for 30 staff, **Planday**, or **Rotaready** £180–£210/mo) = **£160–£330/mo ($200–$415/mo)** with zero USALI reporting. Enterprise incumbents (**Access Hospitality / Procure Wizard**, **Sage Intacct**, **Fourth**, **Fairmas** ~$1,000/mo) cost $400–$1,200+/property/mo. **Realistic ARPU: $180/property/mo (~£140/mo).**
- **SAM / 3-Yr SOM:** **$16.20M SAM** (largest English-speaking international SAM) | 3%–5% SOM = **$0.49M–$0.81M ARR** (midpoint **$0.65M**, ~300 properties).
- **USALI & Strategic Wedge:** Very high USALI adoption (backed by HOSPA and regional PE/management groups) alongside UK GAAP (FRS 102) statutory accounts. Acute 2025–2026 UK National Minimum Wage and employer National Insurance increases make Open Hospitality's unified **USALI P&L + Labor-to-RevPAR** analytics an urgent margin-protection wedge.

#### 3. Australia & New Zealand (ANZ) *(Recommended Expansion Wave #3)*
- **Supply & Targetable ICP:** **Australia:** ~4,100–5,000 commercial hotels/motels/serviced apartments totaling **340,662 rooms** (Tourism Research Australia, Dec 2025; 71%–72.9% occupancy, ADR ~A$240). **New Zealand:** ~1,500–1,700 commercial properties totaling **~78,000+ rooms** (65.4% occupancy). Clean commercial skew (~70%) = **~4,300 targetable properties** (~3,400 AU + ~900 NZ).
- **WTP & Incumbent Benchmarks:** Highest SMB cloud-stack spend: **Xero AU** (A$107–A$240+/mo) + **Deputy AU** (A$220–A$325/mo for 25 staff) / **Humanforce** / **Tanda** = **A$330–A$625/mo ($215–$405 USD/mo)** with zero native USALI operating statements, night-audit ingestion, or portfolio DSCR rollups. **Realistic ARPU: $190/property/mo (~A$290/mo).**
- **SAM / 3-Yr SOM:** **$9.80M SAM** | 3%–5% SOM = **$0.29M–$0.49M ARR** (midpoint **$0.39M**, ~172 properties).
- **Tactical Launch Rule:** Lead with **USALI Accounting + Night Audit + BI + Time-Clock (exporting hours/allowances to Xero Payroll / Employment Hero)** so Australia's notoriously complex **Hospitality Industry (General) Award (HIGA)** penalty-rate engine does not delay GTM.

#### 4. DACH (Germany, Austria, Switzerland) *(Recommended Wave 2 Continental Wedge)*
- **Supply & Targetable ICP:** Germany (~10,400 hotels + ~3,300–6,620 *Hotels garnis*; ~812k–964k rooms; 68.1% occ, ADR €109, record 497.5M overnights), Austria (~10,900 hotel/inn businesses / ~310k rooms), Switzerland (4,356 reporting hotels / 144,814 rooms). Excluding <20-key family *Gasthöfe/Pensionen* (~55%), ~40% = **~13,500 targetable properties** (DE ~8,500, AT ~3,200, CH ~1,800).
- **SAM / 3-Yr SOM:** **$29.97M SAM** (#2 raw SAM at **$185/mo** blended ARPU) | 1%–2% SOM = **$0.30M–$0.60M ARR** (midpoint **$0.45M**).
- **Wedge:** **Do not try to displace DATEV** (unassailable *Steuerberater* statutory ledger monopoly). Enter as a **DATEV-connected USALI Controlling + Multi-Property BI + ArbZG Time-Tracking layer** with automated **SKR03/SKR04/SKR70 ↔ USALI-12** cross-walk, undercutting **Fairmas (~$1,000/mo)** at ~$185/mo.

#### 5. Middle East / GCC *(Recommended #4 Opportunistic Fast-Follower — UAE First)*
- **Supply & Targetable ICP:** ~11,200+ establishments / **~490,000–500,000 operational rooms** (>616,000 projected by 2030). **UAE:** ~214k–218k rooms (Dubai alone = 827 properties / 154,264 rooms at 80.7% occupancy, DET). **Saudi Arabia:** 2,847 licensed hotels (171,650 branded keys + 94,500 pipeline rooms under Vision 2030). Targetable 20–250 key midscale/hotel-apartment/boutique ICP: **~4,500 properties** (~850 UAE, ~2,400 KSA, ~1,250 rest of GCC).
- **SAM / 3-Yr SOM:** **$11.61M SAM** at highest ARPU (**$215/mo**) | 1.5%–3% SOM = **$0.17M–$0.35M ARR** (midpoint **$0.26M**).
- **Wedge:** **100% HMA-mandated USALI adoption.** **UAE** is an immediate English-speaking beachhead targeting 3–4 star hotel-apartments and regional groups frustrated by legacy **Infor SunSystems** ($500–$1,500+/mo + six-figure consulting fees). Defer **Saudi Arabia** until Open Hospitality can justify AWS Riyadh hosting (PDPL/NCA in-Kingdom data residency) + ZATCA Phase 2 clearance + Arabic RTL UI.

#### 6. Western & Southern Europe (France, Spain, Italy) *(Wave 3)*
- **Supply & Targetable ICP:** France (14.9k–16.6k hotels / ~620k–646k rooms), Spain (~17k open hotels / ~905k rooms), Italy (33,199 *alberghi* / ~1.09M rooms) = **~65,000–66,800 hotels / ~2.61M–2.64M rooms**. Targetable 20–250 key ICP (~42%): **~27,500 properties** (IT ~12,500, ES ~8,500, FR ~6,500).
- **SAM / 3-Yr SOM:** **$46.20M SAM** (#1 raw SAM at **$140/mo** blended ARPU) | 0.5%–1.0% SOM = **$0.23M–$0.46M ARR** (midpoint **$0.35M**).
- **Constraint:** Highest regulatory fragmentation — 3 languages + 3 statutory charts (**PCG**, **PGC**, **OIC**) + 3 incompatible real-time government fiscalization mandates (**Factur-X/PDP**, **VeriFactu**, **FatturaPA/SdI**) + local champions (**Pennylane/Skello**, **Zucchetti/TeamSystem**, **Factorial**).

#### 7. Mexico & LATAM *(Open-Core / Partner-Led)*
- **Supply & Targetable ICP:** Mexico (27,948 hotels / 909,719 rooms, SECTUR), Brazil (~540k Cadastur rooms across ~30k+ properties), Rest of LATAM (~25k+ properties / ~650k+ rooms). Targetable 20–250 key ICP (~22%–25%): **~18,000 properties** (MX ~7,000, BR ~5,500, Rest ~5,500).
- **SAM / 3-Yr SOM:** **$18.36M SAM** (#3 raw SAM at **$85/mo** ARPU) | 0.75%–1.5% SOM = **$0.14M–$0.28M ARR** (midpoint **$0.20M**).
- **Constraint:** Severe fiscalization (**Mexico SAT CFDI 4.0 + PAC *timbrado***, **Brazil NF-e/NFS-e/SPED/eSocial**). Best approached via US-affiliated Mexican resort corridors (Cancun, Los Cabos, CDMX) and partner-led/open-core adoption rather than direct GTM.

#### 8. India *(Open-Core / Community-Led)*
- **Supply & Targetable ICP:** **2,008 branded hotels / 196,464 rooms** + surging **114,151-room pipeline** (+58% YoY, Hotelivate 2024–25); ~8,000–12,000 organized properties (~375k–450k rooms). Targetable ICP: **~8,000 properties** (growing 12%–15%/yr).
- **SAM / 3-Yr SOM:** **$5.76M SAM** (#8 SAM due to **$60/mo** compressed local ARPU vs. TallyPrime $5–$14/mo & Zoho Books $9–$36/mo) | 1.5%–3% SOM = **$0.09M–$0.17M ARR** (midpoint **$0.13M**).
- **Constraint:** Complex dynamic room-tariff GST slabs, ₹5 Cr IRP/IRN e-invoicing, TDS/TCS, and desktop TallyPrime dominance. Strong long-term open-source community play for scaling 5–30 property Indian chains, low near-term SaaS ARR yield.

---

## Part B — Required New Integrations (Top 3 Markets + Secondary Waves)

### B.1 PMS Connectors (File/Email Ingestion & Direct API)

| Market | Dominant Regional PMSs | API Openness & Commercial Model | Architectural Strategy |
| :--- | :--- | :--- | :--- |
| **Global Cross-Region** | **Mews**, **Cloudbeds**, **Oracle OPERA Cloud (OHIP)** | **Mews:** API-first Connector API + webhooks + 1,000+ app marketplace.<br>**Cloudbeds:** OAuth 2.0 REST API + webhooks.<br>**Oracle OHIP:** Gated enterprise gateway; **metered per-API-call billing** + formal partner certification. | **Wave 1 Direct APIs:** Build **Mews** and **Cloudbeds** first (highest multi-region ROI across UK, CA, EU, ANZ). Add **OHIP** for enterprise chains; keep email/file ingestion for legacy OPERA v5. |
| **Canada** | **Oracle OPERA**, **Cloudbeds**, **Mews**, **Maestro PMS (Northwind)**, **RoomKeyPMS**, **Visual Matrix** | **Maestro & RoomKeyPMS:** Partner-gated APIs (huge Canadian resort/independent base). **Visual Matrix:** Gated franchise exports. | Existing OPERA/HotelKey/Choice/AutoClerk parsers + Mews/Cloudbeds + email/PDF/XML fallback for Maestro & RoomKeyPMS. |
| **UK & Ireland** | **Guestline / Rezlynx (The Access Group)**, **Mews**, **Protel (Planet)**, **OPERA**, **Cloudbeds** | **Guestline:** Gated partner ecosystem (Access Group suite); scheduled report email + certified API. **Mews:** Open/API-first. | Email/CSV night-audit ingestion handles Guestline Day 1; pursue Guestline partner API once UK pipeline validates. |
| **Australia & NZ** | **RMS Cloud**, **SiteMinder / Little Hotelier**, **Newbook (Storable)**, **Mews** (acquired Clarity Hospitality) | **RMS Cloud:** Gated partner API (dominant in ANZ independents, serviced apartments & trust accounting). **Mews:** Open API-first. | Mews + universal night-audit email parser Day 1; RMS Cloud partner API in Wave 2. |
| **DACH** | **Apaleo**, **Protel (Planet)**, **SIHOT**, **Mews**, **OPERA Cloud** | **Apaleo:** Gold-standard **headless, self-serve API-first** sandbox & Apaleo Store. **Protel / SIHOT:** Gated cloud web-services & legacy FIAS exports. | **Apaleo** is the fastest, cleanest DACH direct API connector; email/file exports cover Protel/SIHOT on-prem. |
| **FR / ES / IT** | **Mews**, **Cloudbeds**, **RoomRaccoon**, **Amenitiz**, **Zucchetti / Ericsoft** (IT), **Misterbooking / Thaïs** (FR) | Mostly gated regional APIs held together by local fiscalization moats (**NF525** in FR, **FatturaPA** in IT). | Rely on Mews/Cloudbeds + universal file/email ingestion until Wave 3. |
| **India & UAE/GCC** | **OPERA Cloud**, **IDS Next**, **eZee Absolute (Yanolja Cloud)**, **Hotelogix**, **Cloudbeds**, **Mews** | **eZee & Hotelogix:** Partner REST APIs. **IDS Next:** Gated enterprise. **OPERA Cloud:** Dominates GCC 4–5 star hotels. | OPERA XML/PDF/OHIP covers UAE luxury/upscale; eZee/Hotelogix cover India/GCC midscale. |

---

### B.2 Non-QuickBooks Accounting / General Ledger Services

**Critical Finding:** QuickBooks Online (QBO) is dominant in the US and Canada, but is a **minority player in UK, ANZ, DACH, Southern Europe, India, and UAE** (Intuit completely exited France in 2023/2024 and exited India).

| Region | Dominant GL Platform(s) | Secondary / Multi-Property Players | API & Technical Integration Posture |
| :--- | :--- | :--- | :--- |
| **Canada** | **QuickBooks Online Canada** | **Xero**, **Sage 50 CA** (desktop), **Sage Intacct** / NetSuite | **QBO Canada** uses a **siloed regional edition** — US sales-tax logic does NOT port; requires provincial line-item `TaxCodeRef` (5% GST, 13–15% HST, GST+PST in BC/SK/MB, GST+QST in QC). Sage 50 CA requires desktop bridge/CSV export. |
| **UK & Ireland** | **Xero** & **Sage** (huge established hospitality base) | QBO UK (HMRC MTD VAT `TaxCodeRef`), FreeAgent, **Sage Intacct** (multi-property groups) | **Xero** (OAuth 2.0 REST — see pricing/quota trap below), **Sage Accounting** (OAuth 2.0 REST), **Sage Intacct** (REST + XML). **Sage 50 UK** is desktop-only (use file export/bridge). |
| **Australia & NZ** | **Xero** (**>60%** online SMB/advisor share) | **MYOB** (**~20–25%** via AccountRight & MYOB Business), QBO (small) | **Xero** is mandatory MVP; **MYOB Business API** uses OAuth 2.0 REST + OData filtering + `x-myobapi-key`/`x-myobapi-version` headers (covers cloud + local desktop files). |
| **DACH (DE/AT/CH)** | **DATEV** (undisputed *Steuerberater*/CPA standard) | Lexware, Sage DE, Bexio (CH) | **Mandatory:** **DATEV Buchungsstapel (EXTF Category 21 CSV)** + **DATEV Accounting API** (`accounting:extf-files` & `accounting:documents` for GoBD receipts via OAuth 2.0 SmartLogin/mIDentity). Must map USALI → **SKR03 / SKR04 / SKR70** with exact German **BU-Schlüssel** (7% lodging VAT, 19% F&B VAT, 0% city tax), Debitor accounts (`10000+`), and GoBD immutable *Storno* reversals. |
| **Benelux (NL/BE)** | **Exact Online** | Twinfield, AFAS, Yuki | **Exact Online REST API** is **strictly siloed by country** (NL and BE require separate app registrations/tokens); every line requires explicit `VATCode` mapped to official return boxes and validated EU VAT IDs. |
| **France** | **Pennylane** & **Sage** | **Cegid** (Loop / XRP Sprint), EBP *(QBO exited France)* | **Pennylane API** (Company/Firm/Partner OAuth 2.0); **Cegid Developers Portal** (fragmented by product suite). |
| **Spain & Italy** | **Spain:** Sage Spain, Wolters Kluwer (`a3innuva`), Holded.<br>**Italy:** **TeamSystem**, **Zucchetti**, Fatture in Cloud | Local compliance-first tools dominate. | Export-first (CSV/XML) + Holded/TeamSystem APIs in Wave 3. |
| **India** | **TallyPrime** (overwhelming SME/CA standard) | **Zoho Books** (leading cloud alternative), Busy | **TallyPrime:** Desktop-first, no native cloud API — exposes local HTTP port `9000` accepting **XML (`<ENVELOPE>/<VOUCHER>`)** via local sync agent or export.<br>**Zoho Books:** Clean OAuth 2.0 REST/JSON API with native GST/SAC handling. |
| **UAE / GCC** | **Zoho Books** (~38–40% of active UAE SME cloud connections) & **TallyPrime** | Xero & QBO (>30% combined cloud share), **Infor SunSystems** (4–5 star hotels), NetSuite/Odoo | **Zoho Books API** (native FTA UAE VAT & 9% Corporate Tax) + **Xero/QBO** cover cloud UAE hotels; Open Hospitality itself replaces/augments SunSystems in midscale/upscale properties. |

> **CRITICAL ENGINEERING NOTE — Xero API Tiered Pricing & `/Journals` Trap (2025/2026 Model):**
> - **Rate Limits:** 5 concurrent calls, 60 calls/min per tenant, 10,000 calls/min app-wide, **1,000 calls/day (Starter)** or **5,000 calls/day (Core+)**. Batch up to **50 items/request** (max 3.5 MB).
> - **Pricing Tiers (AUD/mo):** Starter Free (5 orgs), Core ~A$35 (50 orgs, 10 GB egress), Plus ~A$245 (1,000 orgs, 50 GB egress; requires App Certification), **Advanced ~A$1,445 (10,000 orgs, 250 GB egress; requires Security Assessment + Use-Case Approval)**; egress overage ~A$2.40/GB (POST/PUT ingress is free).
> - **Crucial Endpoint Split:** Pushing daily hotel night-audit entries uses **`/ManualJournals`**, which is **available on ALL tiers** (including Starter/Core). Reading the full system-generated double-entry audit trail via **`/Journals`** is locked behind the **Advanced tier (A$1,445/mo)**. Design our Xero adapter around `/ManualJournals` + `/Accounts` + `/Invoices` + `/BankTransactions` to stay on Starter/Core/Plus!
> - **Build vs. Unified API:** Build **native** adapters for **QBO (US/CA/UK)**, **Xero**, and **DATEV EXTF/API** (core GL control over tax codes, tracking categories, and balancing). Evaluate a unified API (**Apideck**, **Codat**, or **Merge**) only for Wave 2/3 long-tail ledgers (MYOB, Sage Accounting, Exact Online, Pennylane, Zoho Books).

---

### B.3 Bank Integrations (Open Banking Replacing US-Only Plaid)

| Region | Recommended Aggregator(s) | Regulatory Regime | Re-Consent & UX Mechanics | Licensing & Commercial Strategy |
| :--- | :--- | :--- | :--- | :--- |
| **Canada** | **Plaid Canada** (primary) + **Flinks** (backup for strongest Canadian FI/credit-union coverage) | Transitioning to Canada's Consumer-Driven Banking Framework | OAuth at Big 5 banks; screen-scraping fallback at smaller FIs. | Usage-based commercial contracts; **fastest immediate lift** by parameterizing existing `PlaidAdapter` (`country_codes: ["CA"]`). |
| **UK** | **Plaid UK**, **TrueLayer**, **Yapily**, **Tink (Visa)**, **Enable Banking** *(WARNING: **GoCardless Bank Account Data / Nordigen** sunsetted its free tier and closed self-serve signups in 2025 — enterprise-only now!)* | **UK Open Banking Standard (OBIE/OBL)** regulated by **FCA** | **FCA 90-Day Reform:** Users **no longer re-authenticate with their bank via SCA every 90 days** — only a simple in-app consent reconfirmation is needed (dramatically lower drop-off). | Operate as an agent/technical service provider under an aggregator's **FCA AISP umbrella** (Plaid/TrueLayer/Enable Banking) to avoid direct FCA authorization overhead. |
| **EU (DACH, FR, ES, IT, Benelux)** | **Tink (Visa)**, **Enable Banking**, **Yapily**, **TrueLayer**, **Plaid EU** | **PSD2 / RTS** (evolving toward **PSD3 / FIDA**) | **180-Day SCA Exemption:** Amended PSD2 RTS doubled bank SCA re-auth from 90 to **180 days**. *Watchout:* German corporate/commercial accounts (**FinTS/EBICS**) have uneven PSD2 coverage — validate corporate coverage with Tink, Enable Banking, or finAPI. | Operate under aggregator's passportable EEA AISP umbrella + eIDAS QWAC/QSEAL certs. |
| **Australia** | **Basiq** (CDR + legacy fallback), **Fiskil**, **Yodlee AU** | **Consumer Data Right (CDR)** (ACCC & OAIC) | Explicit CDR consent dashboard (up to 12-month expiry), mandatory revocation & deletion flows. | Direct **CDR Accredited Data Recipient (ADR)** status requires heavy ASAE 3150 audit. **Best path:** operate as a **CDR Representative** under **Basiq**. |
| **New Zealand** | **Akahu** (dominant NZ aggregator) | Moving to statutory **Customer and Product Data Act** | OAuth at API-enabled NZ banks (ANZ, ASB, BNZ, Westpac) + managed connectors. | Usage-based SaaS pricing via Akahu; low regulatory friction. |
| **India** | **Account Aggregator (AA)** via TSPs (**Setu**, **Perfios**, **Finvu**, **CAMS Finserv**) governed by **Sahamati** | **RBI NBFC-AA** consent architecture (no scraping) | Explicit consent artifact approved in user's AA app. | **Licensing Constraint:** Pulling directly from RBI AA requires being a regulated **FIU** (RBI/SEBI/IRDAI/PFRDA entity). Non-regulated hospitality SaaS should ingest bank feeds via **Zoho Books / Tally / statement parsers** or a licensed partner. |
| **UAE & KSA (GCC)** | **Lean Technologies** ("Plaid of MENA"), **Tarabut** | **CBUAE Open Finance** (UAE) & **SAMA Open Banking** (KSA) | Bank OAuth / SCA flows. | Operate under Lean's licensed infrastructure rather than seeking direct CBUAE/SAMA TPP licenses. |

> **Pragmatic Shortcut:** Across UK, ANZ, and Europe, most target hotels already maintain live bank feeds inside **Xero / QBO / Pennylane**. Open Hospitality should support **dual bank-feed ingestion**: (1) Direct Open Banking (`Plaid` CA/UK/EU, `Basiq` AU, `Akahu` NZ, `Tink/Enable Banking` EU) AND (2) pulling reconciled bank feed transactions via the Accounting API where Open Banking licensing is prohibitive.

---

### B.4 Payment Integrations Across All Three Layers

#### Layer 1: Hotel Merchant Acquirers & Gateways (Settlement Reconciliation vs. PMS & Bank)
Hotels face chronic reconciliation drift from **multi-day pre-authorizations, split folios, tips/gratuities, Dynamic Currency Conversion (DCC), net settlement (fees/chargebacks/rolling reserves deducted before bank payout), and T+2 to T+5 batch lag**.

| Market | Dominant Hotel Acquirers / Gateways | Reconciliation & Integration Mechanics |
| :--- | :--- | :--- |
| **Global / Multi-Region** | **Adyen**, **Worldpay (FIS)**, **Elavon (U.S. Bank)**, **FreedomPay** (P2PE gateway middleware), **Planet** (hospitality acquirer + DCC + VAT refunds), **Stripe Terminal** | **Adyen:** Unified gateway + acquirer; clean Settlement Detail Reports (API/webhook/SFTP) mapping PSP refs to bank payouts. **Planet:** Crucial in UK/EU/UAE for **DCC & FX spread** reconciliation. **FreedomPay/Elavon:** Embedded in OPERA ecosystems via structured EOD batch files. **Stripe:** Balance Transactions API cleanly separates gross/fee/net. |
| **Canada** | **Moneris** (dominant Canadian acquirer), **Elavon CA**, **Global Payments**, **Adyen**, **Stripe** | **Moneris** is mandatory for Canadian hotels — must reconcile **Interac debit** batches clearing separately from Visa/MC/Amex. |
| **UK & Europe** | **Worldpay**, **Barclaycard**, **Elavon**, **Adyen**, **Planet**, **FreedomPay**, **Stripe** | Separate Amex direct settlement vs. Visa/MC acquirer batches; match gross PMS tender codes to net bank credits + merchant fee GL lines. |
| **Australia & NZ** | **Tyro** (dominant AU hospitality acquirer), **Windcave** (formerly Payment Express — huge in NZ/AU hotels), **Adyen**, **Stripe**, **Big 4 EFTPOS** | Fast/same-day settlement + **merchant card surcharging** (legally standard in AU/NZ; surcharges attract GST and must reconcile cleanly). |
| **India** | **Razorpay** (online/OTA/direct), **Pine Labs** (dominant physical POS terminals), **PayU**, **HDFC/ICICI** | Reconcile **UPI** (0% MDR, instant/T+1), RuPay, Visa/MC, EMI batches, plus TDS & GST on gateway fees via Razorpay Settlements API / Pine Labs batch files. |
| **UAE & GCC** | **Network International** (dominant MENA acquirer), **Checkout.com**, **Telr**, **Adyen**, **Planet** | Multi-currency + heavy DCC; Network International settlement reports + Amex Middle East separate payouts. |

#### Layer 2: Accounts Payable (AP) Vendor Payout Rails (Replacing US ACH / Bill.com)

| Region | Native Clearing Rails | Compliance & Zero-License Batch Formats | Embedded Payout API / AP Partners |
| :--- | :--- | :--- | :--- |
| **Canada** | **EFT (ACSS / Lynx)** & Interac e-Transfer | **CPA Standard 005** EFT batch file upload | **Plooto** (dominant Canadian SMB AP synced with QBO/Xero), **Wise Business API**, **Airwallex** |
| **UK** | **Faster Payments (FPS)** (24/7 near-instant, up to £1M) & **BACS Direct Credit** (3-day bulk) | **Confirmation of Payee (CoP)** name-check mandatory before release; **BACS Standard 18 / CSV** export | **Modulr** (embedded FPS/BACS API), **Telleroo** (bulk UK AP runs), **Wise Business API**, **Airwallex** |
| **Europe (EU/EEA)** | **SEPA Credit Transfer (SCT)** (T+1) & **SEPA Instant (SCT Inst)** (<10s, 24/7 under EU Instant Payments Reg) | **ISO 20022 `pain.001` XML** universal batch initiation + **Verification of Payee (VoP)** IBAN-to-name check | **Wise Business API**, **Spendesk**, **Pleo**, **Airwallex** |
| **Australia & NZ** | **AU:** Direct Entry (**ABA file**), **BPAY** (Biller Code + CRN), **NPP** (instant). **NZ:** Domestic Direct Credit batch files. | **`.aba` bank batch file** export is a fast, zero-licensing MVP win for AU hotel bookkeepers | **Airwallex** (strong ANZ + global rails), **Wise Business API**, **ApprovalMax / Lightyear** |
| **India** | **NEFT / RTGS / IMPS / UPI** | Beneficiary verification + **TDS (Tax Deducted at Source)** withholding prior to vendor release | **RazorpayX** (payout APIs + vendor TDS), **Cashfree Payouts** |
| **UAE / GCC** | **UAEFTS / WPS** (UAE), **SARIE** (KSA) | Mandatory IBAN; strict separation of payroll WPS SIF vs. trade AP | **Lean Technologies** (A2A), **Alaan / Qashio**, **Airwallex / Wise** |

> **Zero-License AP MVP Strategy:** Ship compliant bank batch file generators (**CPA 005** CA, **BACS** UK, **`.aba`** AU, **ISO 20022 `pain.001`** EU) first with **zero money-transmitter licensing**, then add embedded one-click payouts (**Modulr / Plooto / Airwallex / Wise Business API**) in Wave 2.

#### Layer 3: SaaS Subscription Billing Rails (Stripe Local Payment Methods)
Open Hospitality's `StripeBillingProvider` should enable local bank debits (lower fees + lower churn than cards on B2B SaaS) and transition provisioning to **asynchronous webhook clearing** (`invoice.paid`, `payment_intent.succeeded`, `mandate.updated`) alongside **Stripe Tax** (`automatic_tax[enabled]=true`) and **B2B Tax ID Collection** (`tax_id_collection[enabled]=true` for EU VAT reverse-charge):

| Region | Stripe LPM (`payment_method_types`) | Currency & Clearing Window | Mandate & Regulatory Nuances |
| :--- | :--- | :--- | :--- |
| **Canada** | **Canadian PAD / ACSS** (`acss_debit`) | CAD — 3–5 business days | Electronic PAD mandate via Stripe Checkout; instant bank verification via Financial Connections/Plaid. |
| **UK** | **Bacs Direct Debit** (`bacs_debit`) | GBP — ~7 business days initial; ~4 days subsequent | Bacs Direct Debit Guarantee notice & Stripe-managed mandate. |
| **Australia** | **AU BECS Direct Debit** (`au_becs_debit`) | AUD — ~2 business days (fastest bank debit) | BSB + Account Number with Stripe DDR Service Agreement. |
| **Eurozone (34 SEPA countries)** | **SEPA Direct Debit** (`sepa_debit`) | EUR — ~6 business days initial | Stripe auto-captures SEPA mandate; requires EU VAT reverse-charge ID collection. |
| **India** | **India Cards + UPI AutoPay** (RBI e-Mandate) | INR | **Strict RBI Rules:** (1) One-time **AFA** (3DS/UPI PIN) to register mandate; (2) **Pre-debit notice ≥24h prior** (automated by Stripe Billing); (3) **₹15,000 INR cap** — recurring charges >₹15,000 require fresh AFA every cycle! |

---

### B.5 Payroll, Labor Law & Statutory Tax / E-Invoicing Mandates

#### Payroll & Labor Handoffs (Do NOT Become a Statutory Payroll Processor Internationally)
Open Hospitality should generate clean **approved timecards, shift differentials, earnings, and allowance exports** into certified regional payroll engines:

| Market | Target Payroll / HRIS Integrations | Core Statutory & Hospitality Labor Rules |
| :--- | :--- | :--- |
| **Canada** | **Wagepoint**, **ADP Canada**, **Dayforce**, **QBO Payroll**, **Humi** | **CRA** source deductions (CPP/QPP, EI, T4) + **Service Canada ROE** + **Provincial Employment Standards** (OT differs sharply: ON >44h/wk; BC & AB >8h/day + weekly thresholds; QC >40h/wk; provincial stat holiday formulas). |
| **UK & Ireland** | **Xero Payroll**, **BrightPay**, **Staffology**, **Paycircle**, **Fourth / Deputy** | **HMRC RTI** (FPS/EPS on/before payday), **5.6-week statutory holiday pay** (12.07% irregular/zero-hour accrual or 52-week lookback), **Pension Auto-Enrolment** (ages 22–State Pension, >£10k/yr), **Allocation of Tips Act** (100% tips to staff). |
| **Australia & NZ** | **Employment Hero Payroll (formerly KeyPay)** (best award engine), **Xero Payroll**, **MYOB Payroll**, **Deputy / Tanda** | **Australia:** **HIGA Award** (evening/night/Sat/Sun/public holiday penalties, split-shift allowances, 25% casual loading, junior rates) + **ATO STP Phase 2** (disaggregated pay-run reporting) + Superannuation.<br>**NZ:** Holidays Act 2003 + IRD Payday Filing. |
| **DACH (Germany)** | **DATEV LODAS**, **DATEV Lohn und Gehalt**, **Personio**, **Gastromatic / Papershift** | **ArbZG** (8h/10h daily caps, rest breaks) + **BAG Ruling `1 ABR 22/21` (Sept 2022)** mandating systematic daily time recording for *all* staff + tax-advantaged **Sunday/Night/Holiday surcharges (*SFN-Zuschläge*)**. |
| **FR / ES / IT** | **PayFit / Silae** (FR), **a3innuva / Factorial** (ES), **Zucchetti Paghe** (IT) | FR 35h week + *Convention Collective HCR* + DSN; ES mandatory *Registro de Jornada*; IT CCNL Turismo. |
| **India & UAE** | **Keka**, **greytHR**, **Zoho Payroll**, **Bayzat / ZenHR** (UAE) | India: PF, ESIC, state Professional Tax, salary TDS.<br>UAE: **MOHRE Wage Protection System (WPS)** error-free **SIF bank files** + **End-of-Service Benefits (EOSB)** gratuity (Federal Decree-Law No. 33 of 2021). |

#### Tax, E-Invoicing & Fiscalization Timeline

| Market | Indirect & Lodging Taxes | Statutory Digital / E-Invoicing / Fiscalization Mandates |
| :--- | :--- | :--- |
| **Canada** | **5% GST**, **13–15% HST** (ON/Atlantic), **PST** (BC/SK/MB), **QST** (QC — Revenu Québec) + Municipal Accommodation Tax (**MAT** / **MRDT**) | Multi-layer destination tax-on-tax rules; room-only municipal lodging taxes remitted separately. No real-time e-invoicing clearance. |
| **UK** | **VAT** (20% standard; 5% reduced; 0%/exempt) | **HMRC Making Tax Digital (MTD) for VAT** — mandatory digital links from PMS/Open Hospitality → GL (Xero/Sage/QBO) → HMRC MTD API. |
| **Australia & NZ** | **AU:** 10% GST + **BAS** (ATO). **NZ:** 15% GST (IRD myIR). | Tax-inclusive display rules; GST applies to card surcharges; clean BAS/GST tax codes into Xero/MYOB. |
| **Germany (DACH)** | **7% VAT** (lodging) vs. **19% VAT** (F&B/ancillary) + local *Bettensteuer* | **GoBD** tamper-proof archive; **KassenSichV / TSE** POS fiscalization; **Mandatory B2B E-Rechnung (EN 16931 — XRechnung / ZUGFeRD 2.0.1+):** receipt mandatory **Jan 1, 2025**; issuance **Jan 1, 2027 (>€800k)** and **Jan 1, 2028 (all B2B)**. |
| **France** | **10% VAT** (hotel/restaurant) vs. **20%** (alcohol/standard) + *Taxe de séjour* | **NF525** anti-fraud POS cert + **Factur-X / UBL / CII via accredited PDPs:** receipt for all & large-firm issuance **Sept 1, 2026**; SME issuance & e-reporting **Sept 1, 2027**. |
| **Spain** | **10% IVA** (hotel/F&B) vs. **21%** standard + regional tourist taxes | **SII** (>€6M real-time VAT ledger); **VeriFactu** software tamper-evidence deadline aligned to **Oct 6, 2028** (*RDL 43/2026*); **B2B E-Invoicing (*Crea y Crece*):** **Oct 6, 2027 (>€8M)** / **Oct 6, 2028 (all others)**. |
| **Italy** | **10% IVA** (hotel/F&B) vs. **22%** standard + *Imposta di soggiorno* | **SdI (*Sistema di Interscambio*) & FatturaPA XML:** Live real-time clearance for **all domestic B2B, B2C, and B2G invoices**. |
| **EU-Wide** | Cross-border intra-EU B2B VAT | **EU ViDA:** Mandatory EN 16931 e-invoicing & Digital Reporting Requirements (DRR) starting **July 1, 2030**; national CTC harmonization by **Jan 1, 2035**. |
| **India** | **Hotel GST (Post-Rationalisation):** **0%** (≤₹1,000/night), **5% w/o ITC** (₹1,001–₹7,500/night — 12% slab abolished), **18% w/ ITC** (>₹7,500/night), evaluated **dynamically per room per night on actual transaction value**. | **GSTN / IRP E-Invoicing:** Mandatory B2B IRN + QR code for **AATO >₹5 Crore** (30-day upload cap for ≥₹10 Cr); OTA **TCS** & GSTR-1 / GSTR-2B ITC reconciliation. |
| **UAE & KSA** | **UAE:** 5% VAT + 9% Corporate Tax + Tourism Dirham.<br>**KSA:** 15% VAT + Municipality/Zakat. | **UAE 5-Corner DCTCE / Peppol PINT AE (via FTA ASP):** Pilot July 1, 2026; **Phase 1 (≥AED 50M)** go-live **Jan 1, 2027**; **Phase 2 (<AED 50M)** go-live **July 1, 2027** *(B2B corporate/OTA/MICE hotel invoices IN scope)*.<br>**KSA ZATCA Phase 2 (Fatoora):** Live XML clearance (B2B) & reporting (B2C). |

> **Rule for Sovereign E-Invoicing:** Never build sovereign clearance protocols (SdI, PDP, ZATCA, IRP, Peppol PINT AE) in-house — partner with certified ASPs/PDPs/GSPs (**Avalara, Sovos, Pagero, ClearTax, FTA-accredited ASPs**).

---

### B.6 Benchmarking & Demand Data Feeds
- **STR (by CoStar):** Undisputed global historical **Occ / ADR / RevPAR** baseline across all 8 regions (already implemented in Open Hospitality via `OH-13`). *International quirk:* properties report in **local currency**; multi-currency portfolios require FX-normalized USD/EUR/GBP rollups while respecting STR compset anonymity thresholds.
- **Lighthouse (formerly OTA Insight):** Global standard for **forward-looking demand, rate parity, and Benchmark Insight** — strong complement to lagging STR reports in UK, EU, ANZ, and North America.
- **Fairmas (DACH):** Deeply entrenched in Germany/Austria/Switzerland for **daily/monthly P&L and GOPPAR benchmarking** (USALI + SKR03/04). Supporting Fairmas-compatible exports is a major DACH differentiator.
- **MKG Consulting & Horwath HTL (France/EMEA):** Widely referenced alongside STR across France and EMEA chains.

---

### B.7 Master Integration Priority Matrix

| Wave | Layer | Specific Vendors / Standards | Target Markets | API Openness | Eng. Effort | Build vs. Buy |
| :--- | :--- | :--- | :--- | :--- | :---: | :--- |
| **Wave 1 (MVP: CA, UK/IE, ANZ)** | **Accounting / GL** | **Xero** (`/ManualJournals` OAuth2), **QBO Canada & UK** (regional tax codes) | CA, UK, IE, AU, NZ | High (watch Xero egress/tier caps) | **Med** | **Build Native** behind new `AccountingProvider` protocol. |
| **Wave 1 (MVP)** | **PMS Connectors** | **Mews** (Connector API), **Cloudbeds** (OAuth2), **Universal Email/CSV/XML Night-Audit Parser** (covers Guestline, Maestro, RMS, OPERA v5) | Global | High (Mews/Cloudbeds) | **Med** | **Build Native.** |
| **Wave 1 (MVP)** | **Open Banking** | **Plaid** (`CA`, `GB`, `IE`, core EU) + **Basiq** (AU CDR Rep) + **Akahu** (NZ) | CA, UK, IE, AU, NZ | High | **Med** | **Partner Umbrella** (avoid direct FCA AISP / AU ADR licensing). |
| **Wave 1 (MVP)** | **Payments (SaaS & Acquirers)** | **Stripe LPMs** (`acss_debit`, `bacs_debit`, `au_becs_debit`, `sepa_debit`) + **Stripe Tax**; **Adyen / Stripe / Worldpay / Moneris / Tyro** batch recon | CA, UK, AU, EU | High (Stripe/Adyen); Med (SFTP/CSV) | **Med** | **Build Native**; async webhook provisioning on Stripe. |
| **Wave 1 (MVP)** | **Time-Clock Compliance** | **Per-Property Jurisdiction Kill-Switch** (Biometrics OFF outside US) + **Photo-Free PIN / RFID / QR / Geofenced Mobile** | Global (UK ICO, EU, AU, NZ, QC) | Internal | **Low–Med** | **Mandatory Legal Gate** prior to any non-US sale. |
| **Wave 1 (MVP)** | **AP Bank Batch Files** | **CPA 005** (CA), **BACS** (UK), **`.aba`** (AU) batch exports | CA, UK, AU | Standard file specs | **Low** | **Build Native** (zero money-transmitter licensing). |
| **Wave 2 (DACH & Deep Local)** | **Accounting / GL** | **DATEV Buchungsstapel (EXTF Cat. 21)** + **DATEV Accounting API**, **Sage Intacct / Accounting**, **MYOB Business** | DACH, UK, CA, AU | Med | **High** | **Build Native** for DATEV + Sage Intacct; consider **Apideck/Codat** for MYOB/Sage Accounting. |
| **Wave 2** | **PMS Connectors** | **Apaleo** (API-first), **Oracle OPERA Cloud (OHIP)**, **RMS Cloud**, **Guestline**, **Protel** | DACH, UK, ANZ, Global | Apaleo: Very High; OHIP/RMS/Guestline: Gated | **High** | Prioritize **Apaleo** (low lift) + **OHIP** (enterprise unlock). |
| **Wave 2** | **Open Banking & AP APIs** | **Tink (Visa)** or **Enable Banking** (EU/DACH corporate banks) + **Flinks** (CA); **ISO `pain.001`** + **Modulr / Plooto / Airwallex / Wise Business API** | DACH, EU, UK, CA, AU | High | **Med** | Replaces deprecated GoCardless self-serve; unlocks one-click AP. |
| **Wave 2** | **Payroll Handoffs & E-Invoicing** | **Xero Payroll**, **BrightPay/Staffology** (UK), **Wagepoint** (CA), **DATEV LODAS / Personio** (DE), **Employment Hero/KeyPay** (AU HIGA); **XRechnung/ZUGFeRD** (DE) | UK, CA, DE, AU | Med–High | **Med** | Export shift/allowance payloads; delegate statutory calc to local payroll. |
| **Wave 3 (S. EU, UAE, India)** | **Accounting, Open Banking, Fiscalization** | **Zoho Books** (UAE/IN), **Pennylane / Cegid** (FR), **Exact Online** (NL/BE), **TallyPrime** (IN XML), **Lean Tech** (UAE/KSA), **Razorpay / Pine Labs / Network Int'l**, **UAE Peppol PINT AE**, **FR PDP**, **IT SdI**, **ES VeriFactu**, **IN IRP**, **UAE WPS SIF** | FR, ES, IT, NL/BE, UAE, IN | Mixed / Regulated | **Very High** | **Zoho Books** unlocks UAE + cloud India; **partner with ASPs/PDPs/GSPs** for sovereign e-invoicing. |

---

## Part C — Language Localizations, Regional Conventions & Biometric Compliance

### C.1 Language & Locale Tiers

#### Tier 1 — Anglophone Markets + Mandatory Quebec French (`en-GB`, `en-CA`, `fr-CA`, `en-AU`, `en-NZ`)
Low-to-moderate translation lift, **high regional terminology, formatting, and statutory precision**:

| Locale | Currency & Number Format | Date / Time | Tax Terminology (vs. US Sales/Occupancy Tax) | Accounting & Banking Terms | Payroll & Labor Terms |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **`en-CA` + `fr-CA`** (Canada / Quebec) | CAD `$1,234.56` (`en-CA`) / `1 234,56 $` (`fr-CA`) | `YYYY-MM-DD` / `DD/MM/YYYY` | **GST / HST / PST / QST** (TPS / TVQ in QC) + Municipal Accommodation Tax (MAT) | **EFT** (5d Transit + 3d Institution + Account), **Comptes clients / fournisseurs** (`fr-CA`) | **SIN / NAS** (vs. SSN), **CPP/QPP & EI**, **TD1 / TP-1015.3**, **Vacation Pay (4–6%)**, provincial OT (ON >44h, BC >8h/day & >40h/wk, QC >40h) |
| **`en-GB`** (UK & IE) | GBP `£1,234.56` / EUR `€1,234.56` | `DD/MM/YYYY`, 24h | **VAT** (Output VAT / Input VAT, split rates on rooms vs. F&B; city/visitor levy) | **Debtors / Creditors** (AR/AP), **Nominal Ledger** (GL), **BACS / Faster Payments** (Sort Code 6d + Account 8d), **SEPA** (IE IBAN) | **Holiday Pay** (5.6 wks statutory), **National Insurance (NI)**, **PAYE / RTI**, **NINO / UTR** (vs. SSN), **Monthly** pay dominant |
| **`en-AU` / `en-NZ`** | AUD `$1,234.56` / NZD `$1,234.56` | `DD/MM/YYYY`, 12h/24h | **GST** (10% AU / 15% NZ), **BAS** (Business Activity Statement) | **BECS / NPP** (**BSB** 6d + Account in AU; 16d Bank-Branch-Acct-Suffix in NZ) | **TFN** (AU) / **IRD** (NZ), **Superannuation** (AU) / **KiwiSaver** (NZ), **HIGA Award** penalties, **STP** (Single Touch Payroll) |

> **HARD LEGAL GATE — Quebec Bill 96 (*Charter of the French Language*, CQLR c. C-11):**
> - **§ 52.1 (Software Vendors):** All software marketed in Quebec must be available in French on **terms no less favourable** and with **at least equivalent technical characteristics**.
> - **§ 41 & Francization (Employers):** Workers have a statutory right to work in French across ERP, HRIS, accounting, and timekeeping tools. Effective **June 2025**, Bill 96 lowered OQLF Francization thresholds from 50 to **25+ employees** — capturing nearly every 20–250 key Quebec hotel.
> - **§§ 45 / 52:** Automated notifications, digital portals, error messages, and employee prompts must be accessible in French.
> - **Impact:** Launch **English Canada** in Wave 1a (~80% of Canada), and ship complete **`fr-CA`** (Management UI, Kiosk, Keycloak login, PDF packets, notices) in Wave 1b before selling to Quebec properties or pan-Canadian chains with Montreal/Quebec City hotels.

#### Tier 2 — Continental Europe (`de-DE/AT/CH`, `fr-FR`, `es-ES`, `it-IT`) + North American Spanish (`es-US` / `es-MX`)
- **Immediate US Multiplier — North American Spanish (`es-US` / `es-MX`) on Kiosk UI:** Per AHLA/BLS hospitality workforce studies, Hispanic workers comprise **~38% of the US hotel workforce**, **33%–50% of housekeeping**, and **24%–33% of front-desk staff**. Shipping Spanish on the Kiosk UI is an immediate US sales differentiator *before* any international launch.
- **German (`de-DE`, `de-AT`, `de-CH`):** Mandatory for DACH GMs, controllers, and hourly staff. Distinct number formats: `1.234,56 €` (`de-DE`/`de-AT`) vs. `CHF 1’234.56` (`de-CH`). Requires **USALI 12th Ed. (net of VAT) ↔ SKR03/SKR04/SKR70** dual cross-walk.
- **French (`fr-FR`), Spanish (`es-ES`), Italian (`it-IT`):** Required for Wave 3 SMB adoption alongside statutory charts (PCG, PGC, OIC).

#### Tier 3 — Growth Markets (`en-IN`/`hi-IN`, `en-AE`/`ar-AE`)
- **India (`en-IN` + optional `hi-IN` kiosk):** English suffices for management/accounting, but UI/reports need **Indian numbering (`₹1,23,456.00` lakh/crore)** and GST HSN/SAC terminology; Hindi (`hi-IN`) kiosk option boosts hourly staff adoption.
- **UAE / GCC (`en-AE` + `ar-AE` RTL):** English dominates Dubai/Abu Dhabi finance teams, but Saudi Arabia and MOHRE/government-facing HR notices require full **Arabic (`ar-AE`/`ar-SA`) Right-to-Left (RTL)** support (requiring CSS logical properties in Tailwind: `ps-`/`pe-`/`ms-`/`me-` instead of `pl-`/`pr-`/`ml-`/`mr-`).

### C.2 Three-Layer Locale Architecture (Management vs. Kiosk)
Open Hospitality must decouple locales into three independent layers rather than a single org-wide language toggle:
1. **Organization / User Management Locale:** GM, Controller, Owner Portal, PDF/Excel packets, AI Copilot responses, and Keycloak authentication emails/screens.
2. **Kiosk Device Default Locale:** Per `KioskDevice` / `Property` (e.g., `fr-CA` in Montreal, `de-DE` in Munich, `en-US` in San Jose).
3. **Per-Employee Kiosk Locale + 1-Tap On-Screen Switcher:** Persist `preferred_locale` on `Employee` (auto-applied upon PIN/badge identification) AND expose a prominent idle-screen language pill (`EN | ES | FR | DE | PL | PT | TL | HI | AR`) so multilingual housekeeping/kitchen staff punch in their native language without altering management UI.

---

### C.3 Deep Dive: Facial Recognition & Biometric Time-Clock Compliance Matrix

| Jurisdiction | Governing Law / Landmark Ruling | Legal Classification & Core Rule | Routine Hotel Attendance Verdict |
| :--- | :--- | :--- | :--- |
| **UK** | **UK GDPR Art. 9**, **DPA 2018**, **ICO Enforcement Notice vs. *Serco Leisure* (Feb 2024)** | Special Category Data. In **Feb 2024**, the ICO ordered **Serco Leisure & 7 trusts** (38 sites, 2,000+ staff) to **cease all facial recognition & fingerprint attendance tracking and destroy all templates within 3 months**. Ruled FRT fails necessity/proportionality when PINs/cards exist, and **employee consent is invalid** due to employer power imbalance without a genuinely detriment-free alternative + DPIA. | **Effectively banned** as mandatory/default. Must default **OFF**; PIN/RFID primary. |
| **EU (General)** | **EU GDPR Arts. 4(14), 9(1)–(2), 35 (DPIA)** | Biometrics for unique identification prohibited unless Art. 9(2) exception met. EDPB & national DPAs treat employee consent (Art. 9(2)(a)) as **presumptively invalid** due to subordination; Art. 9(2)(b) fails strict necessity because PIN/RFID cards exist. | **Near-total prohibition** across EU hospitality. |
| **France** | **GDPR Art. 9 + CNIL *Règlement type*** | CNIL restricts workplace biometrics to high-security zones (hazardous materials/restricted assets); routine timekeeping via face/fingerprint is sanctioned. | **Prohibited** for hotel shift clocking. |
| **Germany** | **GDPR Art. 9 + § 26 BDSG + DSK Guidance + § 87(1)(6) BetrVG** | DSK/state DPAs dismantle biometric time-clocks as unnecessary under § 26 BDSG. **Crucially, even non-biometric mandatory punch photos trigger Works Council (*Betriebsrat*) co-determination (§ 87(1)(6) BetrVG)** and proportionality challenges! | **Prohibited** for biometrics; **photo-on-punch also high risk** — photo-free PIN/NFC mandatory! |
| **Spain / Italy** | **GDPR Art. 9 + AEPD (ES) / Garante (IT)** | AEPD and Garante repeatedly fined employers for facial/fingerprint clocks; Italy deems biometric attendance unlawful absent explicit domestic labor statute. | **Prohibited** for hotel shift clocking. |
| **Canada (Federal / ROC)** | **PIPEDA § 5(3)** + OPC Biometric Guidance + ***Turner v. Telus* (2005 FC 1601; aff'd *Wansink* 2007 FCA)** | Permitted *only* if passing the 4-part OPC proportionality test: (1) demonstrable legitimate need (not mere convenience), (2) effectiveness, (3) proportionality to sensitivity, (4) **less-invasive alternatives exhausted**. | **High risk / Restricted.** Documented necessity + transparent notice + friction-free opt-out required. |
| **Canada (Quebec)** | **Quebec Law 25 + AELFIT (IT Act) §§ 44–45 + CAI** | **§ 44:** Express, free opt-in consent; **cannot be mandatory**; friction-free alternative required. **§§ 44–45:** Any biometric database must be **declared to the CAI at least 60 days BEFORE going into service**. CAI aggressively rejects routine employee attendance convenience. | **Blocked** without 60-day CAI filing + strict opt-in + PIN alternative. |
| **Australia** | **Privacy Act 1988 (Cth) APP 3 + *Jeremy Lee v. Superior Wood Pty Ltd* [2019] FWCFB 2946** | Biometrics = "sensitive information". Fair Work Commission Full Bench held **§ 7B(3) employee records exemption does NOT cover collection**; firing an employee for refusing a biometric scanner was **unlawful** (coerced consent invalid). | **Opt-in only** (never mandatory); requires PIA, notice, and non-biometric fallback. |
| **New Zealand** | **Biometric Processing Privacy Code 2025 (BPPC)** (in force **Nov 3, 2025**; Amendment No. 1 **May 1, 2026**; legacy grace period ended **Aug 3, 2026**) | Secondary legislation under Privacy Act 2020. **Rule 1** imposes a strict statutory proportionality test proving lower-risk options (PIN/RFID) cannot achieve the goal; "general efficiency/security" is explicitly insufficient. **Rule 10** bans inferring traits (emotion/health/demographics). | **Effectively prohibited** for routine hotel time-clocking. |
| **India** | **DPDP Act 2023 §§ 7(i), 8** | § 7(i) permits employment-related "legitimate uses" subject to § 8 safeguards (encrypted templates, no raw-image retention, deletion on exit, breach reporting). | **Permissible with safeguards** (encrypted templates, notice, auto-purge, PIN option). |
| **UAE** | **PDPL (Federal Decree-Law No. 45 of 2021)** (+ DIFC/ADGM) | Biometrics = Sensitive Personal Data. Requires explicit consent or labor-law necessity + **DPIA**, multilingual notice, and cross-border transfer compliance. | **Permissible** with explicit notice, DPIA, and data-residency review. |

**Compliant Global Kiosk Strategy (Matching Deputy, Tanda, Fourth, Harri, Kelio):**
Ship a modular **`kiosk_auth_mode`** per property:
1. **`pin`** — Unique Employee ID + hashed 4–6 digit PIN on wall tablet (global zero-risk default).
2. **`badge_nfc` / QR** — RFID/NFC key fob, proximity card, or QR badge scan (fastest for kitchen/housekeeping; fully GDPR/ICO/BPPC/BetrVG compliant).
3. **Geofenced Mobile Punch** — GPS/Wi-Fi checked *only* at punch moment (never continuous location tracking).
4. **`photo_audit`** *(Opt-in, non-biometric)* — Raw snapshot purely for visual manager review (zero facial vector extraction) with Legitimate Interest notice and configurable short auto-purge (e.g., 14–30 days). *Disabled by default in Germany/EU.*
5. **`biometric_opt_in`** *(Explicitly gated per jurisdiction)* — **OFF by default outside US**; requires valid jurisdiction rule, localized notice, signed employee release, per-employee opt-out without penalty, and (for `CA-QC`) verified 60-day CAI pre-deployment declaration.

---

## Part D — Open Hospitality Codebase Readiness Audit & Engineering Roadmap

> **Implementation Progress Update (2026-12-30):** **Phases 0A through 2A are now implemented on `main`** — closing the original P0/P1 audit gaps documented below. Shipped capabilities include: multi-currency/locale & photo-free PIN kiosk compliance (`Phase 0A–0B`), `AccountingProvider` port + Xero OAuth2 + QBO CA/UK tax codes + regional CoA templates (`Phase 0C`), multi-country Plaid + 8 regional deposit rails + multi-currency Stripe 2-tier (`$49`/`$149`) billing (`Phase 0D`), `EN | ES | FR` multilingual kiosk/auth + flexible pay schedules (`Phase 1A`), DATEV EXTF Cat 21 + zero-license UK BACS / AU `.aba` / CA CPA 005 / EU SEPA `pain.001` AP batches (`Phase 1B`), direct Mews & Cloudbeds PMS APIs (`Phase 1C`), and **Phase 2A DACH/EU** (full German `de-DE/AT/CH` UI/kiosk/Keycloak localization, **Apaleo** headless PMS API, and **Enable Banking EU/DACH PSD2** + **TrueLayer UK/EU** Open Banking adapters). Remaining Phase 2B+ targets: Basiq (AU CDR), Akahu (NZ), Oracle OPERA Cloud (OHIP), and UAE (Zoho Books / Lean Tech).

*Original static audit baseline of `/Users/csharpl/Desktop/open-hospitality` (commit `fafb2dc`, retained below for historical traceability).*

### D.1 What Our Codebase ALREADY Gets Right (Strong Head Start)
- **Fail-closed biometric jurisdiction table (`src/usali/biometric_rules.py:1-68`):** `biometric_rules_for(jurisdiction)` encodes ONLY `US-CA` and raises `UnknownBiometricJurisdiction` for everything else. Both enrollment (`src/usali/face_enrollment.py:151-170`) and kiosk matching (`src/usali/kiosk.py:281-298`) refuse/disable automatically when unencoded.
- **Self-hosted Tier-2 ONNX inference (`src/usali/face_match.py:14-40,154-210`):** CPU-only local ONNX (`det_10g.onnx` + `w600k_r50.onnx`, sha256-pinned). **Zero third-party vendor ever receives a face** — eliminating EU sub-processor and vendor-transmission liabilities.
- **Data minimization & human-in-the-loop (`face_enrollment.py:76-127,250-275`, `docs/reference/biometric-attendance.md:148-204`):** AES-256-GCM encrypted embeddings at rest, no API read path for embeddings, `notice_version`/`notified_on` stamped on `EmployeeFaceTemplate`, hard deletion on termination or `DELETE /api/employees/{id}/face-template`, and human approval gate (never blocks a punch — defends against GDPR Art. 22 / automated decisioning claims).
- **Clean port pattern on Payroll & Bank Feeds:** `PayrollProvider` (`src/usali/payroll_provider.py`) and `BankFeedProvider` (`src/usali/bank_provider.py`) already provide adapter abstractions (which Accounting still lacks).

### D.2 Critical Codebase Gaps Blocking International Launch

| Severity | Domain | Exact File & Line Pointers | Concrete Gap & Required Fix |
| :---: | :--- | :--- | :--- |
| **P0 (Legal Blocker)** | **Mandatory Punch Photo & Global Biometric Flags** | `src/usali/kiosk.py:84-90,557-564,631-636`<br>`src/usali/config.py:189,206,213`<br>`src/usali/face_enrollment.py:173-224`<br>`src/usali/biometric_rules.py:34-35` | 1. `POST /api/kiosk/punch` requires `photo: UploadFile` unconditionally + global 90-day retention (`config.py:189`) → make `photo` optional when `kiosk_auth_mode ∈ ('pin', 'badge_nfc')` + add PIN-pad UI in `KioskPage.tsx` + per-property photo retention.<br>2. `USALI_BIOMETRIC_MATCHING_ENABLED` & `USALI_BIOMETRIC_NOTICE_VERSION` are process-wide env vars → move to per-property/jurisdiction DB config.<br>3. `requires_written_release` & per-employee `biometric_opt_out` are unwired → enforce signed release & zero-friction PIN opt-out.<br>4. Add `CA-QC` 60-day CAI declaration gate (`date.today() >= cai_declaration_date + 60d`).<br>5. `_device_session()` (`kiosk.py:84-90`) is still single-org founding-org bound → resolve `org_id` from `KioskDevice`. |
| **P0 (Data Corruption)** | **US-Only Number & Date Parsers** | `src/usali/normalize.py:6-43` | `parse_amount()` strips `,` and assumes `.` decimal (`_PAREN_AMOUNT_RE`) — **European `1.234,56 €` will crash or silently parse off by 100×!** Date parsers (`%m-%d-%y`, `%m/%d/%Y`, English `%b %d %Y`) assume US MDY/English. Make parsers locale/format-parameterized (`decimal_sep`, `thousands_sep`, `date_order`). |
| **P0 (Revenue Blocker)** | **No `AccountingProvider` Protocol & Closed Integration Constraints** | `src/usali/models.py:748-797`<br>`src/usali/integrations.py:80-86,612-651`<br>`src/usali/qbo_push.py`<br>`src/usali/integrations_api.py:579-675`<br>`mapping/gl_accounts_usali.yaml:46-49` | `OrgIntegrationCredential` `CheckConstraint` locks `accounting ∈ {'qbo'}` and `payroll ∈ {'gusto', 'adp'}`. `resolve_qbo()` returns concrete `QboClient` with hardcoded Intuit OAuth scopes and QBO JE shapes. **Fix:** Extract `AccountingProvider` protocol, generalize `qbo_push` → `accounting_push`, add Xero / QBO-CA / QBO-UK / DATEV adapters, and add selectable VAT/GST CoA templates + `statutory_account_code` on `GlAccount`. |
| **P0 (Billing & Banking)** | **US-Locked Plaid, Stripe & ACH Deposit Vault** | `src/usali/plaid_adapter.py:84-85`<br>`src/usali/bank_provider.py:46-70`<br>`src/usali/models.py:1470,1538-1546,2529-2610`<br>`src/usali/deposit_accounts.py:40-78`<br>`src/usali/billing_provider.py:150,236`<br>`src/usali/config.py:305-311`<br>`frontend/src/lib/piiSeal.ts:52` | 1. `PlaidAdapter` hardcodes `country_codes: ["US"]`, `language: "en"`; `BankConnection` pins `provider IN ('plaid')` (`models.py:2543`); `BankAccount`/`BankTransaction` drop `iso_currency_code` → parameterize Plaid countries, relax provider constraint for Basiq/Akahu/Tink/Enable Banking, add `currency` column.<br>2. `StripeBillingProvider` uses one global USD `stripe_price_id` + static `"$39 / property / month"` without `automatic_tax` or `tax_id_collection` → multi-currency price map + LPMs + Stripe Tax + async webhook provisioning.<br>3. `DepositAccount` mandates `(sealed_account, sealed_routing, checking|savings)` and vault hardcodes `ssn_sealed` → replace with rail-tagged sealed JSON (`us_ach`, `uk_bacs`, `sepa_iban`, `ca_eft`, `au_becs`) and polymorphic `tax_id_type` + `tax_id_sealed`. |
| **P1 (UX & Formatting)** | **Zero Frontend i18n & Hardcoded `en-US` / `USD` / `$`** | `frontend/package.json:15-25`<br>`frontend/src/lib/format.ts:5-14`<br>`frontend/src/lib/week.ts:7`<br>`frontend/src/pages/{Dashboard,PayrollDashboard,Employees,Benchmarks,Portfolio,Bridge,Billing,Schedule,Kiosk,Signup,PropertyConfig}Page.tsx`<br>`frontend/src/components/StrSummaryStrip.tsx:10` | No `i18next`/`react-i18next`; 34 pages (~37.3k LOC) contain raw English strings and 15+ files hardcode `'en-US'`, `'USD'`, `$`, `MM/DD/YYYY`, and `JURISDICTIONS = ['US-CA', 'US-FL']`. Add `i18next`, React `LocaleProvider` (`Intl.NumberFormat`/`Intl.DateTimeFormat`), and `country_code`/`currency`/`locale` columns on `Property` (`models.py:846-903`). |
| **P1 (Backend Render & AI)** | **Hardcoded `$` in Reports, Alerts & LLM Grounding** | `src/usali/packet_render.py:38,63-76`<br>`src/usali/packet.py:336-369`<br>`src/usali/notifications.py:238`<br>`src/usali/anomalies.py:118-120`<br>`src/usali/ai_tools.py:130-132`<br>`src/usali/llm_provider.py:412-435` | Hardcoded `"Amount ($)"`, `"ADR ($)"`, `"RevPAR ($)"`, `"GOPPAR ($)"`, literal `$` in emails/anomalies/AI tool summaries, and `_CURRENCY_TOKEN_RE` in `verify_grounding()` assumes `$` + `.` decimals (breaks `£`, `€`, `₹`, `CHF`, `AED`, comma decimals). |
| **P1 (Payroll Cadence)** | **Hardcoded 14-Day Biweekly Pay Grid & US-Only Labor Rules** | `src/usali/models.py:1653`<br>`src/usali/pii_api.py:378-428`<br>`src/usali/timecards.py:55`<br>`src/usali/overtime_rules.py:122-139`<br>`src/usali/sick_leave_rules.py:63-98`<br>`src/usali/property_config_api.py:259` | `put_pay_schedule` enforces `% 14` biweekly anchor (breaks UK/EU monthly and weekly/semi-monthly pay cycles); `wage_jurisdiction` is `String(10)` and defaults to `"US-FEDERAL"`; rulesets only encode `US` & `US-CA`. |
| **P1 (Auth i18n)** | **Hardcoded English Keycloak Realm & Themes** | `keycloak/realm-usali.json`<br>`scripts/cloud/keycloak-theme/open-hospitality/login/oh-email-otp.ftl`<br>`keycloak/themes/usali/login/login.ftl` | Missing `internationalizationEnabled: true` & `supportedLocales`; `.ftl` templates hardcode English strings instead of `${msg("...")}` keys backed by `messages_*.properties`. |

---

### D.3 Phased Engineering & Rollout Roadmap

#### Phase 0 — Multi-Currency, i18n, Privacy & Rail-Port Foundation *(~4–6 eng-weeks)*
1. **Property Schema & Locale Foundation:** Add `country_code`, `currency` (ISO 4217), `locale` (BCP 47), `kiosk_auth_mode` (`pin | badge_nfc | photo_audit | biometric_opt_in`), and `punch_photo_retention_days` to `Property`; widen `wage_jurisdiction` (`String(20)`); remove `America/Los_Angeles` / `US-FEDERAL` defaults on non-US properties.
2. **Locale-Safe Parsing, Formatting & AI Grounding:** Make `src/usali/normalize.py` locale-aware; parameterize currency/dates across `packet_render.py`, `packet.py`, `notifications.py`, `anomalies.py`, `ai_tools.py`, and `llm_provider.py` (`_CURRENCY_TOKEN_RE`); introduce `i18next` + `react-i18next` + `LocaleProvider` in `frontend/` and enable Keycloak `internationalizationEnabled` + `${msg(...)}` bundles.
3. **Photo-Free Kiosk & Per-Property Biometric Gate:** Make `photo` optional on `POST /api/kiosk/punch`, add hashed employee PIN + PIN-pad UI in `KioskPage.tsx`, move biometric enablement/notices to DB per property, wire `requires_written_release` + `biometric_opt_out`, and fix multi-org kiosk tenancy (`kiosk.py:84-90`).
4. **International Integration Ports:**
   - Extract `AccountingProvider` protocol and drop rigid `OrgIntegrationCredential` provider `CheckConstraint`.
   - Generalize `DepositAccount` + `piiSeal.ts` to rail-tagged sealed payloads (`us_ach`, `uk_bacs`, `sepa_iban`, `ca_eft`, `au_becs`) + polymorphic `tax_id`.
   - Parameterize `PlaidAdapter` (`country_codes`, `language`), relax `BankConnection.provider` constraint, and add `currency` to `BankAccount`/`BankTransaction`.
   - Upgrade `StripeBillingProvider` with multi-currency prices, `automatic_tax`, `tax_id_collection`, and async LPM webhook provisioning.

#### Phase 1 — Wave 1 Launch: Canada, UK & Ireland, ANZ + US Spanish Kiosk *(~6–8 eng-weeks)*
- **Immediate US Quick Win:** Ship **`es-US` / `es-MX` Kiosk UI** + `Employee.preferred_locale` + 1-tap idle kiosk language pill.
- **Canada (Wave 1a English → Wave 1b Quebec):** QBO Canada provincial GST/HST/PST/QST tax codes, Plaid Canada (+ Flinks fallback), Moneris settlement reconciliation, Stripe `acss_debit`, CPA 005 AP export, Wagepoint/ADP CA timecard handoff. Wave 1b adds full **`fr-CA`** translation (Bill 96) + `CA-QC` 60-day CAI biometric pre-filing gate (Law 25).
- **UK & Ireland (Wave 1):** **`en-GB`** terminology & VAT CoA pack, **Xero** `/ManualJournals` adapter + QBO UK MTD VAT, **Mews & Cloudbeds** direct PMS APIs, Plaid UK/IE, Worldpay/Adyen/Stripe settlement recon, Stripe `bacs_debit`/`sepa_debit`, BACS batch AP export, **Monthly/Weekly pay schedules**, HMRC RTI payroll export (Xero Payroll / BrightPay / Staffology), and **biometrics hard-disabled by default** (ICO *Serco* compliance).
- **Australia & NZ (Wave 1):** **`en-AU`/`en-NZ`** terminology & GST/BAS CoA pack, **Xero** adapter (already built for UK!), **Basiq** (AU CDR Representative) + **Akahu** (NZ), Tyro/Windcave settlement recon, Stripe `au_becs_debit`, **`.aba`** AP batch export, and timecard/allowance export to **Employment Hero (KeyPay) / Xero Payroll** for HIGA award calculation (biometrics hard-disabled in NZ under BPPC 2025; opt-in PIN-first in AU under *Lee v. Superior Wood*).

#### Phase 2 — Wave 2 Expansion: DACH Controlling Wedge & UAE Opportunistic Beachhead *(~8–12 eng-weeks)*
- **DACH (`de-DE/AT/CH`):** Full German UI/Kiosk/Keycloak/Reports, **Apaleo** direct PMS API, **DATEV Buchungsstapel (EXTF Cat. 21)** + **DATEV Accounting API**, `statutory_account_code` cross-walk (**USALI-12 ↔ SKR03/SKR04/SKR70**), **Tink / Enable Banking** corporate bank feeds, ISO 20022 `pain.001` AP exports + Wise/Airwallex payouts, XRechnung/ZUGFeRD B2B AP receipt, Fairmas export compatibility, DATEV LODAS/Personio export, and **photo-free PIN/NFC kiosk default** (§ 26 BDSG & BetrVG § 87 compliance).
- **UAE Beachhead (`en-AE`):** **Zoho Books** adapter (also reusable for India), **Oracle OPERA Cloud (OHIP)** certification, **Lean Technologies** Open Banking, Network International / Planet settlement recon, MOHRE **WPS SIF** payroll handoff, and ASP partner evaluation for UAE Peppol PINT AE e-invoicing (2027).

#### Phase 3 — Wave 3 Scale: W. & S. Europe (FR/ES/IT), Saudi Arabia & India *(~8–12 eng-weeks)*
- Full `fr-FR`, `es-ES`, `it-IT`, `hi-IN` kiosk, and `ar-AE`/`ar-SA` **RTL** (Tailwind CSS logical properties `ps-`/`pe-`/`ms-`/`me-`).
- Partner-backed sovereign e-invoicing & fiscalization (**France Factur-X/PDP**, **Italy SdI**, **Spain VeriFactu**, **India GSTN/IRP**, **KSA ZATCA Phase 2**), regional GLs (**Pennylane**, **Exact Online**, **TallyPrime XML agent**), and regional GCP deployment options (`europe-west3` Frankfurt, `me-central1` Doha / AWS Riyadh for KSA PDPL/NCA, `asia-south1` Mumbai).

---

## References & Cited Sources

### Market Sizing & Hospitality Benchmarks (Part A)
- **UK & Ireland:** ONS SIC 55100 Hotel Site/Business Counts; VisitBritain England Hotel Occupancy & ADR; Savills UK Hotel Market; Knight Frank & UKHospitality Margin/NMW Reports; Fáilte Ireland Capacity Census; Irish Hotels Federation (IHF); Crowe Ireland Hotel Survey.
- **Canada:** Hotel Association of Canada (8,391 hotels / 477,378 rooms); Statistics Canada Accommodation Services Revenue (CAD $37.0B); CoStar/STR Canada 2025 Performance; HLT Advisory Branded & Size Distribution; Quebec Bill 96 / OQLF 25-employee Francization rules (June 2025).
- **DACH:** Destatis / Hotelier.de / IHA Germany Hotel Supply; Statistik Austria Hotellerie (2024/25); BFS / HotellerieSuisse 2025; Horwath HTL DACH Chains Report.
- **Western & Southern Europe:** INSEE / Banque des Territoires (France); INE (Spain); ISTAT / Federalberghi / Eurostat (Italy); Skello / Combo / Pennylane / VeriFactu pricing & compliance benchmarks.
- **Australia & NZ:** Tourism Research Australia (340,662 rooms, Dec 2025); CBRE Australia Hotels; MBIE New Zealand Accommodation Data Programme; Deputy / Humanforce / Xero ANZ pricing.
- **India:** Hotelivate Trends & Opportunities (2,008 branded hotels / 196,464 rooms / 114,151 pipeline); HVS Anarock; IBEF; TallyPrime / Zoho Books / Hotelogix pricing.
- **Middle East / GCC:** Dubai DET (827 properties / 154,264 rooms, 80.7% occ); Saudi GASTAT / Ministry of Tourism (2,847 hotels); Knight Frank UAE & KSA Hospitality Reports; Infor SunSystems & GCC compliance benchmarks.
- **Mexico & LATAM:** SECTUR / DataTur / Horwath HTL Mexico (27,948 hotels / 909,719 rooms); Lodging Econometrics LATAM Pipeline; Brazil IBGE / Cadastur / FOHB; CONTPAQi / TOTVS / Buk benchmarks.

### Integrations, Open Banking, Payments & Regulatory Citations (Parts B & C)
- **PMS APIs:** Mews (`https://mews-systems.gitbook.io`), Apaleo (`https://api.apaleo.com`), Cloudbeds (`https://developers.cloudbeds.com`), Oracle OHIP, Guestline/Access Group, RMS Cloud (`https://www.rmscloud.com`), Hotelogix (`https://www.hotelogix.com`).
- **Accounting / GL APIs:** Xero Developer API Limits & 2025/2026 Tier Pricing (`https://developer.xero.com`, `https://www.apideck.com`), DATEV Developer Portal & EXTF Category 21 (`https://developer.datev.de`), Sage (`https://developer.sage.com`), MYOB (`https://developer.myob.com`), Exact Online (`https://www.exactonline.com`), Pennylane & Cegid (`https://www.cegid.com`), Zoho Books (`https://www.zoho.com/books/api`), Intuit QBO Regional Tax (`https://developer.intuit.com`).
- **Open Banking:** UK FCA 90-day re-authentication reform & PSD2 180-day SCA (`https://truelayer.com`, `https://plaid.com`, `https://enablebanking.com`); GoCardless Bank Account Data / Nordigen 2025 free-tier sunset (`https://openbankingtracker.com`); Flinks (`https://flinks.com`); Basiq AU CDR (`https://basiq.io`); Akahu NZ (`https://www.akahu.nz`); Sahamati / Setu India AA (`https://sahamati.org.in`, `https://setu.co`); Lean Technologies MENA (`https://www.leantech.me`).
- **Payments (Acquirers, AP Payouts, Stripe LPMs):** Adyen (`https://www.adyen.com`), Worldpay (`https://www.worldpay.com`), Elavon (`https://www.elavon.com`), Moneris (`https://www.moneris.com`), Tyro (`https://www.tyro.com`), Razorpay (`https://razorpay.com`); Modulr (`https://www.modulrfinance.com`), Telleroo (`https://www.telleroo.com`), Plooto (`https://www.plooto.com`), Airwallex (`https://www.airwallex.com`), Wise (`https://wise.com`); Stripe Local Payment Methods & India RBI e-Mandates (`https://docs.stripe.com/payments/payment-methods`).
- **Biometrics & Workplace Privacy:** UK ICO Feb 2024 *Serco Leisure* Enforcement Notice (`https://ico.org.uk`); EU GDPR Art. 9, CNIL *Règlement type*, German § 26 BDSG & § 87(1)(6) BetrVG, Spain AEPD, Italy Garante; Canada PIPEDA / *Turner v. Telus* (2005 FC 1601) & Quebec Law 25 / AELFIT §§ 44–45 (CAI 60-day filing); Australia *Jeremy Lee v. Superior Wood Pty Ltd* [2019] FWCFB 2946; New Zealand Biometric Processing Privacy Code 2025 (`https://www.privacy.org.nz`, effective Nov 2025 / grace period ended Aug 3, 2026); India DPDP Act 2023 §§ 7(i), 8; UAE PDPL Federal Decree-Law No. 45 of 2021.
- **Tax, E-Invoicing & Labor:** EU ViDA (`https://taxation-customs.ec.europa.eu`), Germany E-Rechnung & BAG `1 ABR 22/21`, France Factur-X/PDP (2026–2027), Spain VeriFactu (2028) & SII, Italy SdI, India Hotel GST post-rationalisation & ₹5 Cr IRP/IRN, UAE 5-Corner Peppol PINT AE (`https://einvoicing.ae`, 2026–2027) & MOHRE WPS SIF, Australia HIGA Award & ATO STP Phase 2.
