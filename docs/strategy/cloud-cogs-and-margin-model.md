# Open Hospitality — Cloud Hosting Costs, COGS & Gross Margin Model

> **Status:** Financial & Infrastructure Unit-Economics Model (Tracked in Git)
> **Last Updated:** 2026-12-30
> **Infrastructure Grounding:** Audited directly against `scripts/cloud/` (`bootstrap.sh`, `deploy_prod.sh`, `deploy_app.sh`, `deploy_auth.sh`, `auth-service.yaml.tmpl`), `.github/workflows/` (`deploy-prod.yml`, `deploy-demo.yml`, `deploy-marketing.yml`, `deploy-email-intake.yml`), `cloudflare/email-intake/wrangler.toml`, and `src/usali/` (`llm_provider.py`, `ai_api.py`, `ai_tools.py`, `pms_sync.py`, `mews_adapter.py`, `cloudbeds_adapter.py`, `apaleo_adapter.py`, `bank_reconciliation.py`, `billing_provider.py`, `ap_batch_export.py`).
> **Pricing Tiers Modeled:** **Core (`$49/prop/mo`)** vs. **Full Back-Office Pro (`$149/prop/mo`)** vs. **Blended Target Mix (`75% Pro / 25% Core = $124/prop/mo`)** vs. **Legacy Flat (`$39/prop/mo` all-in)** benchmark.

---

## 1. Executive Summary

Open Hospitality's serverless-first Google Cloud (`us-west1`) + Cloudflare architecture delivers an ultra-lean early-stage burn and scales cleanly into **top-decile B2B SaaS gross margins (83%–89%+)** once priced at `$49 Core / $149 Pro` — whereas keeping the legacy `$39/prop/mo` all-in placeholder (`scripts/cloud/deploy_prod.sh:75`) compresses fully-loaded gross margin to **51.8%–59.7%** even at 500–1,500 properties.

### 1.1 Baseline Monthly Cloud Burn (Stage 1 Pilot: 1–25 Properties)

| Environment / Configuration | Monthly Fixed Burn | Repo Grounding |
| :--- | :---: | :--- |
| **PROD Pure Cloud Infra (GCP + Cloudflare)** | **$17.40 / mo** | Fits inside `bootstrap.sh` `$25/mo` budget alert (`usali-prod-budget-25`): `db-f1-micro` + 14d backups + CMEK + scale-to-zero Cloud Run + Cloudflare Free. |
| **PROD Full Stage 1 Fixed Stack (+ Postmark SMTP)** | **$32.40 / mo** | `deploy_prod.sh:46–52` refuses deploy without a real SMTP relay (`Postmark` 10k/mo base = `$15.00/mo`) for signup, invites, and Keycloak Email OTP. |
| **Optional DEMO (Always-On)** | **+$14.00 / mo** | Separate `usali-demo` project (`db-f1-micro`, no backups, no CMEK, `min-instances=0`). Combined PROD + DEMO = **$46.40 / mo**. |
| **Optional DEMO (Cloud SQL Paused)** | **+$1.80 / mo** | Stopping `usali-demo` SQL instance drops compute to `$0`; retains 10 GB HDD + Artifact Registry images (**saves $12.20/mo**). |
| **Optional DEMO (Torn Down)** | **$0.00 / mo** | `scripts/cloud/teardown.sh` eliminates all DEMO spend (**saves $168/yr**). |

### 1.2 Break-Even Property Count (Covering Shared Fixed Infrastructure)

*Break-even properties = `Fixed Monthly Infra ÷ Unit Contribution Margin (ARPU − Expected Variable COGS)`.*

| Pricing Plan | ARPU | Expected Var. COGS | Unit Contrib. Margin | Stage 1 PROD (`$32.40/mo`) | Stage 1 PROD + DEMO (`$46.40/mo`) | Stage 2 Growth HA (`$420/mo`) | Stage 3 Scale US (`$1,400/mo`) |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **Core** | $49.00 | $3.50 | $45.50 (92.9%) | **1 prop** *(0.71)* | **2 props** *(1.02)* | **10 props** *(9.23)* | **31 props** *(30.77)* |
| **Pro (Full Back-Office)** | $149.00 | $13.50 | $135.50 (90.9%) | **1 prop** *(0.24)* | **1 prop** *(0.34)* | **4 props** *(3.10)* | **11 props** *(10.33)* |
| **Blended (75% Pro / 25% Core)** | **$124.00** | **$11.00** | **$113.00 (91.1%)** | **1 prop** *(0.29)* | **1 prop** *(0.41)* | **4 props** *(3.72)* | **13 props** *(12.39)* |
| *Legacy Flat (All-In Benchmark)* | *$39.00* | *$9.50* | *$29.50 (75.6%)* | *2 props (1.10)* | *2 props (1.57)* | *15 props (14.24)* | *48 props (47.46)* |

> **Key Takeaway:** **A single paying Pro property (`$149/mo`) covers 4.6× the entire Stage 1 PROD infrastructure stack (`$32.40/mo`)**, and **just 4 Pro properties cover the full Stage 2 Regional High-Availability Cloud SQL + warm-instance upgrade (`$420/mo`)**.

### 1.3 Gross Margin Trajectory (Pilot → Seed → Scale)

| Milestone | Properties | Infra+Var GM% (Blended `$124`) | Fully-Loaded GM% (Blended `$124`) | Infra+Var GM% (100% Pro `$149`) | Fully-Loaded GM% (100% Pro `$149`) | Fully-Loaded GM% *(Legacy `$39`)* |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| **Pilot** | 10 | 88.5% | 80.5% | 88.8% | 82.1% | *41.7%* |
| **Seed** | 100 | 87.7% | 81.3% | 88.1% | 82.8% | *44.4%* |
| **Scale (US Primary)** | 500 | 88.9% | **83.6%** | 89.1% | **84.7%** | *51.8%* |
| **Scale (US + EU Pod)** | 1,500 | **90.2%** | **86.1%** | **90.1%** | **86.8%** | *59.7%* |

*(At 500–1,500 properties, Pro achieves **84.7%–86.8% fully-loaded gross margin** and **89.1%–90.1% infrastructure + variable gross margin**, squarely inside the **83%–89%+** elite vertical SaaS target band.)*

---

## 2. Layer 1 — Shared Fixed Infrastructure Costs (GCP + Cloudflare)

### 2.1 Actual Repository Infrastructure Audit

Every Stage 1 resource below maps directly to committed IaC and deployment workflows in this repository:

| Component | Repo Source | Exact Provisioned Configuration | Cost Engineering Notes |
| :--- | :--- | :--- | :--- |
| **Region** | `scripts/cloud/bootstrap.sh:34` | `us-west1` (Oregon) | GCP Tier 1 pricing (lowest US compute/network rates). |
| **Cloud SQL Postgres 16** | `scripts/cloud/bootstrap.sh:135–172` | `--database-version=POSTGRES_16`, `--edition=enterprise`, `--tier=db-f1-micro` (shared-core, 0.6 GB RAM), `--storage-type=HDD`, `--storage-size=10`, `--availability-type=zonal`, `--assign-ip` (zero authorized networks, IAM Auth Proxy over TLS), `--no-storage-auto-increase`. Hosts two DBs (`usali` + `keycloak`). | PROD adds `--backup-start-time=09:00 --retained-backups-count=14` and CMEK (`ENABLE_CMEK=true`). DEMO disables both. No Serverless VPC Access connector (`$0` idle VPC connector fee). |
| **Cloud KMS (CMEK)** | `scripts/cloud/bootstrap.sh:92–126` | PROD only: `usali-prod/usali-data-key`, 90-day symmetric rotation, bound to Cloud SQL & GCS service agents. | `$0.06/active key version/mo` + `$0.03/10k ops`. |
| **Cloud Run API (`usali-app`)** | `scripts/cloud/deploy_prod.sh:204–215`<br>`scripts/cloud/deploy_app.sh:264–274` | `--memory 2Gi --cpu 2 --cpu-boost --min-instances 0 --concurrency 40 --port 8080`. PROD `--max-instances 4`; DEMO `--max-instances 2`. | Scale-to-zero (`min=0`) + request-based billing leverages GCP's monthly free tier (180k vCPU-s, 360k GiB-s, 2M requests). |
| **Cloud Run Auth (`usali-auth`)** | `scripts/cloud/auth-service.yaml.tmpl:19–89` | Keycloak container (`cpu: 1`, `memory: 1Gi`) + `cloud-sql-proxy:2.14.0` sidecar; `minScale: "0"`, `maxScale: "2"`, `startup-cpu-boost: "true"`. | Zero idle auth bill during Pilot; upgrade to `minScale: "1"` in Stage 2 to remove ~15–25s JVM cold-start latency on login. |
| **Cloud Run Jobs** | `scripts/cloud/deploy_prod.sh:189–226` | `usali-migrate` (`2Gi / 2 vCPU`, 15m timeout) & `usali-invite` (operator-triggered). DEMO runs `usali-migrate-seed` (25m timeout). | Runs only on deploy or invite; negligible compute (<`$0.20/mo`). |
| **Networking / Ingress** | `scripts/cloud/deploy_auth.sh:144–154`<br>`docs/deploy/prod-pilot-runbook.md:176–194` | Cloud Run managed domain mappings (`app.mandati.ai`, `auth.mandati.ai`) behind Cloudflare DNS-only (grey cloud). No Cloud Load Balancer or Cloud Armor in Stage 1. | Avoids `~$18–$55/mo` GCP HTTPS Load Balancer + Cloud Armor base charge until Stage 3 Scale. |
| **Storage, Secrets & Registry** | `scripts/cloud/bootstrap.sh:55–60, 128–133, 295–331` | Artifact Registry (`usali` Docker repo), GCS (`${PROJECT}-usali-prod-photos`, uniform access, CMEK, 90-day lifecycle deletion on `inbox/`), Secret Manager (9 bootstrap secrets + up to 5 optional runtime secrets: SMTP, Gemini, QBO, Stripe key + webhook = 14 versions in PROD; 9 in DEMO). | Secret Manager free tier covers 6 active versions (`$0.06/version` above 6). Artifact Registry free tier covers 0.5 GB (`$0.10/GB` above). |
| **Cloudflare Edge** | `.github/workflows/deploy-marketing.yml`<br>`.github/workflows/deploy-email-intake.yml`<br>`cloudflare/email-intake/wrangler.toml` | Marketing site (`oh.mandati.ai`) on Cloudflare Pages; Email Routing catch-all on `intake.mandati.ai` → `oh-email-intake` Worker (25 MB cap, `workers_dev = false`, HMAC-SHA256 signed POST to `/api/intake/email`). | `$0.00/mo` on Cloudflare Free (Pages unlimited static bandwidth + Email Routing free + Workers 100k req/day free). |
| **Transactional SMTP Relay** | `scripts/cloud/deploy_prod.sh:46–56`<br>`docs/deploy/prod-pilot-runbook.md:44–59` | Postmark (`smtp.postmarkapp.com:587`) required in PROD for `/api/signup/request`, invites, and Keycloak Email OTP SPI (`oh-email-otp.jar`). | `$15.00/mo` base (10,000 emails/mo). DEMO can reuse console notifier (`$0`) or share relay free allocation. |
| **Cloud Scheduler** | *(Not yet deployed)* | Nightly PMS & Bank sync currently triggered via operator/app API; add Cloud Scheduler in Stage 2 (`3 jobs free/account`, `$0.10/job/mo` thereafter). | Essentially free (`$0–$3/mo`). |

### 2.2 Fixed Infrastructure Scaling Stages (Monthly USD)

| Infrastructure Line Item | Stage 1: Pilot (1–25 props)<br>PROD | Stage 1: Pilot<br>Optional DEMO | Stage 2: Growth (26–250 props)<br>HA + Warm Auth/API | Stage 3: Scale (251–1,500 props)<br>US Primary | Stage 3 Add-On:<br>EU/UK Residency Pod |
| :--- | :---: | :---: | :---: | :---: | :---: |
| **Cloud SQL Postgres 16 (Primary)** | $11.10<br>*(db-f1-micro, zonal, 10GB HDD, 14d backups)* | $10.30<br>*(db-f1-micro, zonal, 10GB HDD, no backups)* | $217.00<br>*(db-custom-2-7680, Regional HA, 50GB SSD, backups)* | $475.00<br>*(db-custom-4-15360, Regional HA, 200GB SSD, PITR)* | +$217.00<br>*(europe-west1 HA db-custom-2-7680)* |
| **Cloud SQL Read Replica (BI / Portfolio)** | $0.00 | $0.00 | $0.00 | $115.00<br>*(db-custom-2-7680, zonal)* | $0.00 |
| **Cloud Run `usali-app` (API + SPA)** | $2.50<br>*(2 vCPU/2Gi, min=0, max=4)* | $1.50<br>*(2 vCPU/2Gi, min=0, max=2)* | $55.00<br>*(2 vCPU/2Gi, min=1 warm, max=10)* | $180.00<br>*(2 vCPU/4Gi, min=2 warm, max=25)* | +$75.00<br>*(min=1 warm EU)* |
| **Cloud Run `usali-auth` (Keycloak + SQL Proxy)** | $1.50<br>*(1 vCPU/1Gi, min=0, max=2)* | $1.00<br>*(1 vCPU/1Gi, min=0, max=2)* | $35.00<br>*(1 vCPU/2Gi, min=1 warm, max=4)* | $120.00<br>*(2 vCPU/2Gi, min=2 warm, max=8)* | +$45.00<br>*(min=1 warm EU)* |
| **Global HTTPS Load Balancer + Cloud Armor WAF** | $0.00<br>*(domain mapping)* | $0.00 | $0.00<br>*(Cloudflare WAF)* | $55.00<br>*(GCP LB + Cloud Armor rules)* | +$35.00<br>*(EU LB backend)* |
| **Cloud Run Jobs + Cloud Scheduler / Tasks** | $0.20 | $0.15 | $3.00 | $15.00 | +$3.00 |
| **KMS CMEK + Artifact Registry + Secrets + GCS** | $1.60<br>*(KMS $0.50, AR $0.40, SM $0.50, GCS $0.20)* | $0.85<br>*(no CMEK, 9 secrets)* | $10.00<br>*(50GB GCS + KMS/AR/SM)* | $30.00<br>*(500GB GCS + KMS/AR/SM)* | +$10.00<br>*(EU KMS + GCS)* |
| **Cloud Logging, Monitoring & Audit Sinks** | $0.50<br>*(<50 GiB free)* | $0.20 | $20.00 | $85.00 | +$15.00 |
| **Cloudflare (DNS, Pages, Email Worker, WAF)** | $0.00 *(Free)* | $0.00 *(Shared)* | $25.00 *(Pro $20 + Workers Paid $5)* | $50.00 *(Pro/Add-ons + Workers Paid)* | $0.00 *(Global edge)* |
| **Transactional SMTP Relay (Postmark)** | $15.00 *(10k/mo)* | $0.00 *(Console/shared)* | $55.00 *(50k/mo)* | $115.00 *(125k–300k/mo)* | $0.00 *(Global)* |
| **Xero Partner App Tier (`/ManualJournals`)** | $0.00 *(Starter ≤5 orgs)* | $0.00 | $0.00–$23.00 *(Starter/Core; modeled in Scale)* | $160.00 *(Plus tier ≤1,000 orgs, ~A$245/mo)* | $0.00 *(Global app)* |
| **Total Monthly Fixed Infrastructure** | **$32.40** *(GCP+CF: $17.40)* | **$14.00** *(Paused: $1.80; Off: $0)* | **$420.00** | **$1,400.00** | **+$400.00** *(Total US+EU: $1,800.00)* |

> **Important Stage 1 → Stage 2 Upgrade Trigger:** GCP does **not** offer a financial uptime SLA on shared-core `db-f1-micro` instances, and `minScale: "0"` on Keycloak causes a 15–25s cold start after idle periods. Keep Stage 1 (`$32.40/mo`) during dogfooding and the first ~15–25 pilot properties, then flip to Stage 2 Regional HA (`db-custom-2-7680`, `min-instances=1`, `$420/mo`) once MRR exceeds `~$2,500–$3,000/mo` (~20–25 properties), where Stage 2 fixed infra is <17% of MRR.

### 2.3 PROD vs. DEMO Cost Isolation & Burn Control

| DEMO Operating Mode | DEMO Monthly Cost | Combined Stage 1 Burn (PROD + DEMO) | Annualized DEMO Spend | When to Use |
| :--- | :---: | :---: | :---: | :--- |
| **Always-On DEMO** (`db-f1-micro` running, Cloud Run `min=0`) | **$14.00 / mo** | $46.40 / mo | $168.00 / yr | Active public self-serve trials & investor/sales walkthroughs via `demo.mandati.ai`. |
| **Paused DEMO** (`gcloud sql instances patch usali-demo --activation-policy=NEVER`) | **$1.80 / mo** | $34.20 / mo | $21.60 / yr | Off-cycle weeks; start instance 2 minutes before a live sales call (**saves $12.20/mo = 87%**). |
| **Retired DEMO** (`scripts/cloud/teardown.sh`) | **$0.00 / mo** | $32.40 / mo | $0.00 / yr | Post-pilot once `app.mandati.ai` supports dedicated read-only demo organizations inside PROD. |

---

## 3. Layer 2 — Per-Property Variable COGS (`$49 Core` vs. `$149 Pro`)

### 3.1 Workload & API Metering Grounded in Repo Code

1. **AI Copilot & Morning Briefing (`src/usali/llm_provider.py`, `ai_api.py`, `ai_tools.py`):**
   - **Default model:** `llm_provider.py:101` & `deploy_prod.sh:154` default to `gemini-3.5-flash-lite` (with `gemini-2.5-flash` fallback at `llm_provider.py:248`).
   - **Core Tier (`$49/mo`):** Uses `DeterministicFallbackProvider` (`llm_provider.py:65–97`) — **zero outbound LLM API calls (`$0.00/prop/mo`)**.
   - **Pro Tier (`$149/mo`):** Strictly bounded output caps in `ai_api.py`: `max_tokens=500` on `GET /api/ai/briefing` (`ai_api.py:147`) and `max_tokens=900` on `POST /api/ai/ask` (`ai_api.py:251`). `ai_tools.py:1794–1844` sends only compact frozen JSON USALI facts (top 6 alerts + computed metrics) and truncates conversation history to the last 4 turns × 300 chars.
   - **Monthly Token Budget per Pro Property:**
     - *Morning Briefings:* 30 calls × (~1,800 input + ~400 output tokens) = **54k input / 12k output tokens**.
     - *Ask AI Copilot (Expected = 100 queries/mo):* 100 calls × (~2,400 input + ~600 output tokens) = **240k input / 60k output tokens**.
     - *Total Expected Volume:* **294k input + 72k output tokens/prop/mo** (Heavy = 150 Ask AI queries → **414k input + 102k output tokens**).
   - **Exact Gemini API Cost per Pro Property / Month:**
     - **Gemini Flash-Lite** (`$0.10/1M in`, `$0.40/1M out`): **$0.06/mo** expected (`$0.08/mo` heavy) → modeled conservatively at **$0.15** Low (with retries/overhead).
     - **Gemini 2.5 Flash** (`$0.30/1M in`, `$2.50/1M out`): **$0.27/mo** expected (`$0.38/mo` heavy) → modeled at **$0.45** Expected (includes ~15% Pro-model escalation headroom).
     - **Gemini 2.5 Pro** (`$1.25/1M in`, `$10.00/1M out`): **$1.09/mo** expected (`$1.54/mo` heavy) → modeled at **$1.20** Heavy.

2. **Open Banking Bank Feeds (`src/usali/bank_reconciliation.py`, `plaid_adapter.py`, `enable_banking_adapter.py`, `truelayer_adapter.py`):**
   - `sync_connection` (`bank_reconciliation.py:430–561`) runs 1 `get_accounts` call + incremental cursor `sync_transactions` (typically 1 page/day, capped at `_MAX_SYNC_PAGES = 20`) = **~2 API calls/day (~60 calls/item/mo)**.
   - **Core Tier (`$49/mo`):** Manual/CSV statement import only → **$0.00/prop/mo**.
   - **Pro Tier (`$149/mo`):**
     - **US / Canada (Plaid):** Priced per active connected institution ("item") per month (`$1.50–$4.50/item/mo` depending on commercial tier/volume; incremental cursor syncs incur no extra per-call fee). Typical hotel connects 1–2 items (Operating + Payroll/Merchant clearing).
     - **EU / DACH (Enable Banking):** `~€1.00–€2.00/account/mo` (`~$1.10–$2.20/mo`).
     - **UK / EU (TrueLayer):** `~£1.00–£2.00/account/mo` (`~$1.25–$2.50/mo`).
     - Modeled Pro Open Banking COGS: **$2.00 Low** (1 EU/UK or volume-discounted Plaid item) | **$5.00 Expected** (blended 1.5–2 active bank items across US Plaid + Intl) | **$9.00 Heavy** (2–3 Plaid items at list pricing).

3. **Direct Cloud PMS & Accounting APIs (`src/usali/pms_sync.py`, `mews_adapter.py`, `cloudbeds_adapter.py`, `apaleo_adapter.py`):**
   - **Mews (`mews_adapter.py:262–302`):** 5 POST calls/night (`accountingCategories`, `orderItems`, `payments`, `resources`, `reservations`) = **150 calls/prop/mo** → **$0.00 per-call fee**.
   - **Cloudbeds (`cloudbeds_adapter.py:386–404`):** 2 GET calls/night (`getTransactions`, `getDashboard`) = **60 calls/prop/mo** → **$0.00 per-call fee**.
   - **Apaleo (`apaleo_adapter.py:466–502`):** 3 calls/night (`aggregate-daily`, `units`, `reservations`) = **90 calls/prop/mo** → **$0.00 per-call fee**.
   - **OPERA v5 / Legacy PMS Email Intake (`intake.mandati.ai`):** 30 emails/prop/mo via Cloudflare Email Worker → **$0.00 per-call fee**.
   - **QuickBooks Online & Xero GL Push:** QBO = `$0`; Xero pushes daily entries via `/ManualJournals` (available on Starter/Core/Plus — avoiding the `A$1,445/mo` Advanced tier required for `/Journals`).
   - > **CRITICAL MARGIN WARNING — Oracle OPERA Cloud OHIP:** Unlike Mews, Cloudbeds, and Apaleo, **Oracle Hospitality Integration Platform (OHIP)** requires an enterprise *Oracle Hospitality Integration Cloud Service* / OPN commercial agreement, formal certification, and tiered per-property / volume / streaming-event pricing (e.g., OHIP Streaming event packages and enterprise call-volume tiers). **Never bundle OHIP direct API access into `$49 Core` or `$149 Pro`.** Continue serving OPERA hotels at `$0` variable cost via automated night-audit email intake (`intake.mandati.ai`), and gate direct OHIP API connectivity behind a dedicated **Enterprise OHIP Connector Add-On (`+$50 to +$100/prop/mo`)** so Oracle fees remain margin-accretive.

4. **Payment Processing, Stripe Billing & Stripe Tax (`src/usali/billing_provider.py`):**
   - **Domestic Card:** `2.9% + $0.30` (`$1.72` on `$49`; `$4.62` on `$149`).
   - **Local Payment Methods (LPMs — already wired in `billing_provider.py:28–34` for CAD/GBP/AUD/EUR):**
     - US ACH Direct Debit (`us_bank_account`): `0.8%` capped at `$5.00` (`$0.39` on `$49`; `$1.19` on `$149`).
     - UK Bacs Direct Debit (`bacs_debit`): `1.0%` (min `£0.20`).
     - Eurozone SEPA Direct Debit (`sepa_debit`): `€0.35` flat.
     - Canadian PAD (`acss_debit`): `1.0% + CA$0.40` (capped `CA$5.00`).
   - **Stacked Platform Fees:** Stripe Billing (`0.7%` of recurring volume) + Stripe Tax Basic (`0.5%` in registered tax jurisdictions) = `+1.2%` (`+$0.59` on `$49`; `+$1.79` on `$149`).
   - **Modeled Expected Mix:** Core = `75% Card / 25% LPM` + Billing + Tax (`$1.98/mo`); Pro = `65% Card / 35% LPM` + Billing + Tax (`$5.21/mo`).

### 3.2 Line-by-Line Monthly Variable COGS per Property (USD)

#### Tier A: Core (`$49.00 / property / month`)

| Variable COGS Component | Low Usage | Expected Usage | Heavy Usage | Basis & Assumptions |
| :--- | :---: | :---: | :---: | :--- |
| **Stripe Processing + Billing + Tax** | $0.98 | **$1.98** | $2.80 | Low: 100% LPM (`0.8%`) + Billing (`0.7%`) + Tax (`0.5%`). Expected: 75% Card / 25% LPM + 1.2%. Heavy: 100% Intl Card (`3.9%+$0.30`) + 1.2%. |
| **Open Banking Bank Feeds** | $0.00 | **$0.00** | $0.00 | Pro-only feature (Core uses manual/CSV bank statement upload). |
| **AI Copilot & Morning Briefing LLM** | $0.00 | **$0.00** | $0.00 | Core uses `DeterministicFallbackProvider` (`$0` outbound LLM tokens). |
| **Compute, DB Storage & Egress** | $0.45 | **$0.95** | $1.80 | Cloud Run active vCPU/GiB-s, Postgres rows/JSONB (~15–35 MB/yr/prop), GCS encrypted punch photos, network egress. |
| **Email OTP, Alerts & Inbound Intake** | $0.12 | **$0.27** | $0.60 | Incremental Postmark transactional email (~40–100 emails/prop/mo) + Cloudflare Email Worker intake (30 night audits/mo). |
| **Direct Cloud PMS & GL APIs** | $0.00 | **$0.00** | $0.00 | Mews, Cloudbeds, Apaleo, Email Intake, QBO = `$0/call` (OHIP excluded). |
| **Failed Payment / Dunning / Reserve** | $0.15 | **$0.30** | $0.55 | ~0.6% MRR allowance for ACH/card retries, FX friction, and dispute overhead. |
| **Total Core Variable COGS** | **$1.70** | **$3.50** | **$5.75** | |
| **Core Unit Contribution ($ / %)** | **$47.30 (96.5%)** | **$45.50 (92.9%)** | **$43.25 (88.3%)** | **Target met: ~$3.50/prop/mo (92.9% contribution margin).** |

#### Tier B: Full Back-Office Pro (`$149.00 / property / month`)

| Variable COGS Component | Low Usage | Expected Usage | Heavy Usage | Basis & Assumptions |
| :--- | :---: | :---: | :---: | :--- |
| **Stripe Processing + Billing + Tax** | $2.98 | **$5.21** | $7.90 | Low: 100% LPM (`0.8%`) + 1.2% Billing/Tax. Expected: 65% Card / 35% LPM + 1.2%. Heavy: 100% Intl Card (`3.9%+$0.30`) + 1.2%. |
| **Open Banking Bank Feeds** | $2.00 | **$5.00** | $9.00 | Low: 1 Enable Banking/TrueLayer or discounted Plaid item. Expected: 1.5–2 connected items blended (Plaid US/CA + EU/UK). Heavy: 2–3 Plaid items at list. |
| **AI Copilot & Morning Briefing LLM** | $0.15 | **$0.45** | $1.20 | Low: Flash-Lite (30 briefings + 60 asks). Expected: Gemini 2.5 Flash (30 briefings + 100 asks + 15% Pro headroom). Heavy: 150–180 asks + heavy Gemini 2.5 Pro routing. |
| **Compute, DB Storage & Egress** | $0.90 | **$1.65** | $3.10 | Higher API concurrency (multi-dept managers, portfolio DSCR, AP/AR, time-clock photos, bank reconciliation matching). |
| **Email OTP, Alerts & Inbound Intake** | $0.20 | **$0.45** | $0.90 | Multi-user Email OTP logins, anomaly alerts, AP/AR notices, daily intake (~100–250 emails/prop/mo). |
| **Direct Cloud PMS & GL APIs** | $0.00 | **$0.00** | $0.00 | Mews/Cloudbeds/Apaleo/QBO/Xero `/ManualJournals` = `$0/call` (OHIP gated behind +$50–$100 Enterprise Add-On). |
| **Failed Payment / Dunning / Reserve** | $0.27 | **$0.74** | $1.40 | ~0.5% MRR reserve for retries, bank-debit return fees, and FX rounding. |
| **Total Pro Variable COGS** | **$6.50** | **$13.50** | **$23.50** | *Expected range `$11.50–$14.50` across 80% LPM vs. 100% Card mix.* |
| **Pro Unit Contribution ($ / %)** | **$142.50 (95.6%)** | **$135.50 (90.9%)** | **$125.50 (84.2%)** | **Target met: 90.9% expected contribution margin (90.3%–92.3% across typical LPM/Card band).** |

### 3.3 Why the Legacy `$39 / property / month` All-In Price Breaks Unit Economics

If Open Hospitality bundles Pro capabilities (Plaid live bank feeds `$5.00` + Gemini AI Copilot `$0.45` + full back-office compute/storage/email `$2.10` + Stripe processing/billing/tax `$1.51` + dunning reserve `$0.44`) at a flat **`$39/prop/mo`**:
- **Variable COGS alone = `$9.50/prop/mo` (24.4% of revenue)** → only **`$29.50`** unit contribution (75.6% variable margin — **15.3 percentage points worse** than Pro).
- Once you add realistic hospitality Customer Support / Implementation Ops (`$5.00–$10.00/prop/mo` for PMS mapping exceptions, night-audit onboarding, and bank reconnect tickets), **fully-loaded gross margin collapses to 41.7% at Pilot, 44.4% at Seed, and 51.8% at 500 properties** — well below the 75%–80% institutional B2B SaaS threshold.

---

## 4. Layer 3 — Full P&L & Gross Margin Scaling Model (1 → 1,500 Properties)

### 4.1 Modeling Assumptions

- **Target Blended Mix:** **75% Pro (`$149`) / 25% Core (`$49`)** = **`$124.00/prop/mo` blended ARPU**, **`$11.00/prop/mo` blended Expected Variable COGS** (`0.75 × $13.50 + 0.25 × $3.50`).
- **Fixed Cloud Infra Step Function:**
  - `1–10 props`: Stage 1 PROD (`$32.40/mo`).
  - `50–100 props`: Stage 2 Growth HA (`$420.00/mo`).
  - `500 props`: Stage 3 Scale US Primary (`$1,400.00/mo`).
  - `1,500 props`: Stage 3 Scale US + EU/UK Residency Pod (`$1,800.00/mo`).
- **Support / CS Ops Allocation (Optional SaaS COGS Line):** Standard GAAP SaaS COGS includes frontline technical support and onboarding/mapping triage (separate from S&M and R&D). Modeled realistically with scale leverage:
  - `1 prop`: `$0` (founder dogfood) | `10 props`: `$100/mo` (`$10.00/prop`) | `50 props`: `$450/mo` (`$9.00/prop`) | `100 props`: `$800/mo` (`$8.00/prop`) | `500 props`: `$3,250/mo` (`$6.50/prop`, ~0.5 FTE CS Specialist) | `1,500 props`: `$7,500/mo` (`$5.00/prop`, ~1.5 FTE CS/Implementation).

### 4.2 Primary Scaling Table — Blended Mix (75% Pro / 25% Core = `$124/prop/mo`)

| Properties | MRR | ARR | Fixed Cloud Infra | Variable COGS (`$11/prop`) | Support / CS Ops | Total COGS | Infra+Var GM % | Fully-Loaded GM % | Net Contribution *(pre-S&M/R&D)* |
| :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **1** | $124.00 | $1,488 | $32.40 | $11.00 | $0 | $43.40 | 65.0% | 65.0% | $80.60 / mo |
| **10** | $1,240.00 | $14,880 | $32.40 | $110.00 | $100 | $242.40 | 88.5% | 80.5% | $997.60 / mo |
| **50** | $6,200.00 | $74,400 | $420.00 | $550.00 | $450 | $1,420.00 | 84.4% | 77.1% | $4,780.00 / mo |
| **100** | $12,400.00 | $148,800 | $420.00 | $1,100.00 | $800 | $2,320.00 | 87.7% | 81.3% | $10,080.00 / mo |
| **500** | $62,000.00 | $744,000 | $1,400.00 | $5,500.00 | $3,250 | $10,150.00 | **88.9%** | **83.6%** | **$51,850.00 / mo** |
| **1,500** | $186,000.00 | $2,232,000 | $1,800.00 | $16,500.00 | $7,500 | $25,800.00 | **90.2%** | **86.1%** | **$160,200.00 / mo** |

### 4.3 Side-by-Side Comparison: Pure Pro (`$149`) vs. Blended (`$124`) vs. Legacy Flat (`$39`)

| Properties | Scenario | MRR | ARR | Total COGS *(Fix+Var+CS)* | Infra+Var GM % | Fully-Loaded GM % | Monthly Net Contribution | Annualized Net Contribution |
| :---: | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **1** | **100% Pro (`$149`)** | $149.00 | $1,788 | $45.90 | 69.2% | 69.2% | $103.10 | $1,237 |
| | **Blended (`$124`)** | $124.00 | $1,488 | $43.40 | 65.0% | 65.0% | $80.60 | $967 |
| | *Legacy Flat (`$39`)* | *$39.00* | *$468* | *$41.90* | *-7.4%* | *-7.4%* | *-$2.90* | *-$35* |
| **10** | **100% Pro (`$149`)** | $1,490.00 | $17,880 | $267.40 | 88.8% | 82.1% | $1,222.60 | $14,671 |
| | **Blended (`$124`)** | $1,240.00 | $14,880 | $242.40 | 88.5% | 80.5% | $997.60 | $11,971 |
| | *Legacy Flat (`$39`)* | *$390.00* | *$4,680* | *$227.40* | *67.3%* | *41.7%* | *$162.60* | *$1,951* |
| **50** | **100% Pro (`$149`)** | $7,450.00 | $89,400 | $1,545.00 | 85.3% | 79.3% | $5,905.00 | $70,860 |
| | **Blended (`$124`)** | $6,200.00 | $74,400 | $1,420.00 | 84.4% | 77.1% | $4,780.00 | $57,360 |
| | *Legacy Flat (`$39`)* | *$1,950.00* | *$23,400* | *$1,345.00* | *54.1%* | *31.0%* | *$605.00* | *$7,260* |
| **100** | **100% Pro (`$149`)** | $14,900.00 | $178,800 | $2,570.00 | 88.1% | 82.8% | $12,330.00 | $147,960 |
| | **Blended (`$124`)** | $12,400.00 | $148,800 | $2,320.00 | 87.7% | 81.3% | $10,080.00 | $120,960 |
| | *Legacy Flat (`$39`)* | *$3,900.00* | *$46,800* | *$2,170.00* | *64.9%* | *44.4%* | *$1,730.00* | *$20,760* |
| **500** | **100% Pro (`$149`)** | $74,500.00 | $894,000 | $11,400.00 | **89.1%** | **84.7%** | **$63,100.00** | **$757,200** |
| | **Blended (`$124`)** | $62,000.00 | $744,000 | $10,150.00 | **88.9%** | **83.6%** | **$51,850.00** | **$622,200** |
| | *Legacy Flat (`$39`)* | *$19,500.00* | *$234,000* | *$9,400.00* | *68.5%* | *51.8%* | *$10,100.00* | *$121,200* |
| **1,500** | **100% Pro (`$149`)** | $223,500.00 | $2,682,000 | $29,550.00 | **90.1%** | **86.8%** | **$193,950.00** | **$2,327,400** |
| | **Blended (`$124`)** | $186,000.00 | $2,232,000 | $25,800.00 | **90.2%** | **86.1%** | **$160,200.00** | **$1,922,400** |
| | *Legacy Flat (`$39`)* | *$58,500.00* | *$702,000* | *$23,550.00* | *72.6%* | *59.7%* | *$34,950.00* | *$419,400* |

> **Strategic Pricing Proof:** At 1,500 properties (Open Hospitality's Year 3 SOM benchmark from [`international-expansion-research.md`](./international-expansion-research.md)), moving from `$39` flat to the `$49 Core / $149 Pro` blended model increases **annualized gross profit (Net Contribution) by +$1.50M/year (`$1.92M` vs. `$419k` — a 4.6× cash-generation multiplier)** on the exact same cloud infrastructure footprint.

---

## 5. Layer 4 — LTV, CAC Payback & Margin Protection Guardrails

### 5.1 Lifetime Value (LTV) & CAC Payback Comparison

*Methodology: Standard B2B SaaS `Gross-Margin-Adjusted LTV = (ARPU × 12 × Fully-Loaded GM%) ÷ Annual Logo Churn`. Evaluated at 500-property steady-state Fully-Loaded GM% (`Pro 84.7%`, `Blended 83.6%`, `Core 73.9%`, `Legacy $39 51.8%`). `10% annual churn` = 10-year average lifetime (120 mos); `5% annual churn` = 20-year average lifetime (240 mos, typical for sticky hotel GL/back-office software).*

| Pricing Tier | Steady-State FL GM% (500 props) | Monthly Gross Profit / Prop | Revenue LTV (10% / 5% Churn) | **GM-Adjusted LTV (10% / 5% Churn)** | Payback @ `$600 CAC` *(PLG/Self-Serve)* | Payback @ `$1,500 CAC` *(SMB Outbound)* | Payback @ `$2,500 CAC` *(Trade Show / Direct)* | LTV:CAC @ `$1,500 CAC` *(10% / 5% Churn)* |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **Pro (`$149`)** | **84.7%** | **$126.20** | $17,880 / $35,760 | **$15,144 / $30,289**<br>*(at 1,500p: $15.5k / $31.0k)* | **4.8 mos** | **11.9 mos** | 19.8 mos | **10.1× / 20.2×** |
| **Blended (`$124`)** | **83.6%** | **$103.70** | $14,880 / $29,760 | **$12,444 / $24,888**<br>*(at 1,500p: $12.8k / $25.6k)* | **5.8 mos** | **14.5 mos** | 24.1 mos | **8.3× / 16.6×** |
| **Core (`$49`)** | 73.9% | $36.20 | $5,880 / $11,760 | $4,344 / $8,688 | 16.6 mos | 41.4 mos | 69.1 mos | 2.9× / 5.8× |
| *Legacy Flat (`$39`)* | *51.8%* | *$20.20* | *$4,680 / $9,360* | *$2,424 / $4,848*<br>*(Infra+Var LTV: $3.2k / $6.4k)* | *29.7 mos* | *74.3 mos* | *123.8 mos* | *1.6× / 3.2×* |

> **Go-To-Market Implication:**
> - **At `$39/mo`**, you **cannot afford outbound sales, trade shows, or paid acquisition** — even a modest `$600` PLG CAC takes **29.7 months** to pay back, and a `$1,500` sales-assisted CAC takes **6.2 years** (LTV:CAC = `1.6×` at 10% churn, failing the `≥3×` SaaS threshold).
> - **At `$149 Pro`**, even a `$1,500` sales-assisted CAC pays back in **11.9 months** (`<12-month` elite SaaS benchmark) with **10.1×–20.2× LTV:CAC**. Better yet, closing a **5-property regional management group** at `$5,000` deal CAC (`$1,000/prop`) pays back in **7.9 months** with **15.1×–30.3× LTV:CAC**.
> - **Keep `$49 Core` strictly PLG / self-serve** (zero sales rep touches) as a low-friction wedge that converts into `$149 Pro` once the owner turns on live bank feeds, AP/AR, or AI Copilot.

---

### 5.2 Five Engineering Guardrails Protecting >85% Gross Margins

Every guardrail below is **already built into the repository** or requires a minimal configuration flip:

| # | Cost-Optimization Lever | Repo Grounding | Margin / Dollar Impact | Action / Enforcement Rule |
| :---: | :--- | :--- | :--- | :--- |
| **1** | **Scale-to-Zero DEMO & Budget Alerts** | `scripts/cloud/bootstrap.sh:375–394`, `deploy_app.sh:272`, `auth-service.yaml.tmpl:20`, `teardown.sh` | Keeps Stage 1 PROD GCP+CF at **$17.40/mo** (`<$25` alert); pausing or retiring DEMO saves **$12.20–$14.00/mo** (`$146–$168/yr`). | Keep `min-instances=0` on DEMO permanently; pause `usali-demo` Cloud SQL between demos or retire DEMO once PROD supports read-only sandbox orgs. Keep `--no-storage-auto-increase` on starter SQL disks. |
| **2** | **Gemini Flash-Lite / 2.5 Flash Default + Deterministic Core + Prompt Caching** | `src/usali/llm_provider.py:65–101`, `ai_api.py:147,251`, `ai_tools.py:1794–1844`, `deploy_prod.sh:154` | Caps Pro LLM spend at **$0.06–$0.45/prop/mo** (`<0.3%` of Pro MRR) vs. `$1.50+` on unguarded frontier models; Core = **$0.00**. | Keep `gemini-3.5-flash-lite` / `gemini-2.5-flash` as default, enforce `max_tokens=500/900` and compact frozen JSON facts, gate live Gemini to Pro tier (Core stays on `DeterministicFallbackProvider`), and enable Gemini Context Caching (90% input discount) if system prompts grow past 2k tokens. |
| **3** | **Zero-Fee Cloud PMS APIs & Email Intake Before Metered OHIP** | `src/usali/mews_adapter.py`, `cloudbeds_adapter.py`, `apaleo_adapter.py`, `cloudflare/email-intake/` | **$0.00/prop/mo** PMS ingestion across Mews, Cloudbeds, Apaleo, and OPERA email night-audits (60–150 calls/mo or 30 emails/mo). | Lead sales with zero-fee connectors and `intake.mandati.ai` email ingestion; **never absorb Oracle OPERA Cloud OHIP enterprise/metering fees** into base Pro — price OHIP as a **+$50–$100/prop/mo Enterprise Connector Add-On**. Likewise, keep Xero synced via `/ManualJournals` to avoid Xero's `A$1,445/mo` Advanced tier. |
| **4** | **Stripe Local Payment Method (LPM) Bank-Debit Steering** | `src/usali/billing_provider.py:28–34` (`acss_debit`, `bacs_debit`, `au_becs_debit`, `sepa_debit`) | Switching a `$149 Pro` property from Card (`$4.62/mo`) to US ACH (`$1.19/mo`) saves **$3.43/prop/mo (2.3% of MRR)**. Reaching 75% LPM adoption vs. 100% cards saves **+$46,292/yr** pure gross profit at 1,500 properties (moving from our 35% baseline to 80% LPM saves **+$27,775/yr**). | Add `"us_bank_account"` to `"USD"` in `REGIONAL_PAYMENT_METHOD_TYPES` (`billing_provider.py:29`) alongside existing CAD/GBP/AUD/EUR bank debits, and set bank debit as the default Checkout option for multi-property orgs (bonus: lowers involuntary credit-card expiration churn). |
| **5** | **Stateless AP Bank Batch Files (Zero Money-Transmitter / Payout Fees)** | `src/usali/ap_batch_export.py:1–34` (`uk_bacs`, `au_aba`, `ca_cpa005`, `sepa_pain001`) | **$0.00 per-vendor-payout fee**, zero ACH/wire return exposure, zero float/reserve capital, and zero FinCEN/FCA/AUSTRAC money-transmitter licensing overhead. | Retain stateless bank-upload batch file exports (plus US NACHA ACH) as the default AP disbursement rail included in `$149 Pro`. If embedded one-click payouts (e.g., Wise/Airwallex/Modulr) are added later, pass through or mark up per-transaction payout fees outside SaaS subscription COGS. |

---

## 6. Summary Decision Matrix for Founder & Investors

| Metric | Target Benchmark (Elite B2B SaaS) | Open Hospitality @ 500 Props (Blended `$124`) | Open Hospitality @ 1,500 Props (100% Pro `$149`) | Status |
| :--- | :---: | :---: | :---: | :---: |
| **Infra + Variable Gross Margin** | > 85% | **88.9%** | **90.1%** | Pass |
| **Fully-Loaded Gross Margin (incl. CS Ops)** | 80% – 85%+ | **83.6%** | **86.8%** | Pass |
| **Stage 1 Cloud Burn (PROD GCP+CF)** | < $50/mo | **$17.40/mo** *(+$15 SMTP)* | — | Pass |
| **Stage 2 HA Infra Break-Even** | < 10 customers | **4 properties** | **4 properties** | Pass |
| **LTV : CAC (at `$1,500` SMB CAC, 10% churn)** | ≥ 3.0× | **8.3×** | **10.3×** | Pass |
| **CAC Payback (at `$1,500` SMB CAC)** | < 12–15 mos | **14.5 mos** | **11.6 mos** | Pass |
