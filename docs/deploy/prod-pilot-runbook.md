# Production Pilot Runbook (`app.mandati.ai`)

End-to-end operator guide for standing up the hardened production pilot in a
dedicated GCP project with Cloud KMS CMEK, automated daily Cloud SQL backups,
a clean zero-demo Keycloak realm, real OPERA night-audit email intake, and
optional Intuit QuickBooks Online OAuth — then retiring the old demo project.

Design references:
- [`../design/2026-12-21-sprint1-prod-foundation-opera-qbo-design.md`](../design/2026-12-21-sprint1-prod-foundation-opera-qbo-design.md)
- [`../design/2026-12-21-sprint2-passwordless-email-otp-passkeys-design.md`](../design/2026-12-21-sprint2-passwordless-email-otp-passkeys-design.md)
- [`../design/2026-12-21-sprint3-4-support-access-and-stripe-billing-design.md`](../design/2026-12-21-sprint3-4-support-access-and-stripe-billing-design.md)

---

## 1. Create a new GCP project, link billing, and run hardened bootstrap

Create a dedicated project so PROD credentials, CMEK keys, Cloud SQL data, and
IAM are completely isolated from any demo project:

```bash
export PROD_PROJECT="mandati-prod-01"          # globally unique GCP project ID
export BILLING_ACCOUNT="<your-billing-id>"     # gcloud billing accounts list

gcloud projects create "${PROD_PROJECT}" --name="Open Hospitality Prod"
gcloud billing projects link "${PROD_PROJECT}" \
  --billing-account="${BILLING_ACCOUNT}"
gcloud config set project "${PROD_PROJECT}"
```

Run the hardened bootstrap (`ENV_MODE=prod` automatically turns on
`ENABLE_CMEK=true`, provisions Cloud KMS key ring `usali-prod` + 90-day
rotating symmetric key `usali-data-key`, binds Cloud SQL & GCS service agents
to `roles/cloudkms.cryptoKeyEncrypterDecrypter`, enables 14-day daily Cloud SQL
backups at `09:00` UTC, creates `usali-email-intake-secret`, and skips
`usali-demo-persona-passwords`):

```bash
ENV_MODE=prod scripts/cloud/bootstrap.sh "${PROD_PROJECT}"
```

Verify the bootstrap summary prints `mode: prod (CMEK: true)` and lists a
non-empty `kms:` resource path.

### Create the SMTP secret (required before deploying PROD)

PROD refuses to deploy without a real SMTP relay (self-serve signup and email
OTP depend on real delivery). Store the relay API token (for Postmark, your
Server API Token) in Secret Manager with **no trailing newline**:

```bash
printf '%s' "${SMTP_API_KEY}" | gcloud secrets create usali-smtp-password \
  --project="${PROD_PROJECT}" --replication-policy=user-managed \
  --locations=us-west1 --data-file=-

gcloud secrets add-iam-policy-binding usali-smtp-password \
  --project="${PROD_PROJECT}" \
  --member="serviceAccount:usali-app@${PROD_PROJECT}.iam.gserviceaccount.com" \
  --role="roles/secretmanager.secretAccessor"
```

*(Optional — live Gemini AI Copilot / Morning Briefing)*:

```bash
printf '%s' "${GEMINI_API_KEY}" | gcloud secrets create usali-gemini-api-key \
  --project="${PROD_PROJECT}" --replication-policy=user-managed \
  --locations=us-west1 --data-file=-

gcloud secrets add-iam-policy-binding usali-gemini-api-key \
  --project="${PROD_PROJECT}" \
  --member="serviceAccount:usali-app@${PROD_PROJECT}.iam.gserviceaccount.com" \
  --role="roles/secretmanager.secretAccessor"
```

---

## 2. Deploy clean PROD Keycloak (`auth.mandati.ai`)

Deploy Keycloak with `ENV_MODE=prod` and your Postmark SMTP settings. This:
- builds and unit-tests the first-party Email OTP SPI (`oh-email-otp.jar`) into
  the Keycloak image alongside the Open Hospitality pine-&-brass login theme,
- invokes `make_cloud_realm.py --prod --auth-host https://auth.mandati.ai`
  (stripping all `dev-*` users and demo organizations, pinning the passwordless
  `oh-passwordless-browser` flow with native WebAuthn Passkeys + Email OTP,
  disabling passwords, and keeping `organizationsEnabled: true`,
  `service-account-usali-admin`, clients, and roles), and
- invokes `configure_auth.py --prod` (setting the `usali-admin` client secret,
  granting runtime realm-management roles, applying branding, wiring the
  realm's Postmark `smtpServer` from `usali-smtp-password` so Email OTPs send
  immediately, and ensuring `operator-portal` has `organization` as a default
  scope):

```bash
ENV_MODE=prod \
  AUTH_HOST=auth.mandati.ai \
  APP_HOST=app.mandati.ai \
  SMTP_HOST=smtp.postmarkapp.com \
  SMTP_FROM="Open Hospitality <no-reply@mandati.ai>" \
  SMTP_USERNAME_FROM_SECRET=true \
  scripts/cloud/deploy_auth.sh "${PROD_PROJECT}"
```

Note the Cloudflare DNS records printed at step `[6/6]` for `auth.mandati.ai`.

---

## 3. Configure Workload Identity Federation and the GitHub `prod` environment

### 3a. WIF pool, provider, and deploy SA impersonation

`bootstrap.sh` already created `usali-deploy@${PROD_PROJECT}.iam.gserviceaccount.com`
with `roles/run.admin`, `roles/artifactregistry.writer`, and
`roles/iam.serviceAccountUser` on `usali-app`. Bind GitHub Actions OIDC to it:

```bash
PROJECT_NUMBER="$(gcloud projects describe "${PROD_PROJECT}" --format='value(projectNumber)')"
REPO="csharp36/open-hospitality"
DEPLOY_SA="usali-deploy@${PROD_PROJECT}.iam.gserviceaccount.com"

gcloud iam workload-identity-pools create github \
  --project="${PROD_PROJECT}" --location=global --display-name="GitHub Actions"

gcloud iam workload-identity-pools providers create-oidc github-oidc \
  --project="${PROD_PROJECT}" --location=global \
  --workload-identity-pool=github \
  --display-name="github.com" \
  --issuer-uri="https://token.actions.githubusercontent.com" \
  --attribute-mapping="google.subject=assertion.sub,attribute.repository=assertion.repository" \
  --attribute-condition="assertion.repository == '${REPO}'"

POOL="projects/${PROJECT_NUMBER}/locations/global/workloadIdentityPools/github"
gcloud iam service-accounts add-iam-policy-binding "${DEPLOY_SA}" \
  --project="${PROD_PROJECT}" \
  --role="roles/iam.workloadIdentityUser" \
  --member="principalSet://iam.googleapis.com/${POOL}/attribute.repository/${REPO}"

echo "PROD_GCP_WIF_PROVIDER=${POOL}/providers/github-oidc"
echo "PROD_GCP_DEPLOY_SA=${DEPLOY_SA}"
```

### 3b. GitHub `prod` environment variables

In GitHub → **Settings → Environments → New environment → `prod`** (optionally
add required reviewers), configure these **Environment variables**:

| Variable | Required | Value |
| --- | --- | --- |
| `PROD_GCP_PROJECT` | yes | `${PROD_PROJECT}` (e.g. `mandati-prod-01`) |
| `PROD_GCP_WIF_PROVIDER` | yes | `projects/<number>/locations/global/workloadIdentityPools/github/providers/github-oidc` |
| `PROD_GCP_DEPLOY_SA` | yes | `usali-deploy@${PROD_PROJECT}.iam.gserviceaccount.com` |
| `PROD_AUTH_HOST` | yes | `auth.mandati.ai` |
| `PROD_APP_HOST` | yes | `app.mandati.ai` |
| `PROD_INTAKE_HOST` | no | `intake.mandati.ai` (default) |
| `PROD_SMTP_HOST` | yes | e.g. `smtp.postmarkapp.com` (PROD fails fast if unset) |
| `PROD_SMTP_PORT` | no | `587` (default) |
| `PROD_SMTP_USERNAME` | no | Fixed relay username (leave empty for Postmark when using `PROD_SMTP_USERNAME_FROM_SECRET=true`) |
| `PROD_SMTP_USERNAME_FROM_SECRET` | yes for Postmark | `true` (mounts `usali-smtp-password` into both `USALI_SMTP_USERNAME` and `USALI_SMTP_PASSWORD`) |
| `PROD_SMTP_FROM` | no | e.g. `Open Hospitality <no-reply@mandati.ai>` (must match SPF/DKIM sender signature) |
| `PROD_LLM_PROVIDER` | no | `gemini` to bind `usali-gemini-api-key`; unset for deterministic mode |
| `PROD_LLM_MODEL` | no | `gemini-3.5-flash-lite` (default when `PROD_LLM_PROVIDER=gemini`) |
| `PROD_QBO_BASE_URL` | no | `https://sandbox-quickbooks.api.intuit.com` (sandbox) or `https://quickbooks.api.intuit.com` (live) |
| `PROD_QBO_AUTHORIZE_URL` | no | `https://appcenter.intuit.com/connect/oauth2` (default) |
| `PROD_QBO_TOKEN_URL` | no | `https://oauth.platform.intuit.com/oauth2/v1/tokens/bearer` (default) |
| `PROD_QBO_CLIENT_ID` | when QBO set | Intuit App Client ID (secret lives in Secret Manager as `usali-qbo-client-secret`) |
| `PROD_BILLING_PROVIDER` | no | `stripe` to bind live Stripe billing; unset/`none` to keep billing disabled |
| `PROD_STRIPE_PRICE_ID` | when billing set | Stripe recurring per-property Price ID (`price_...`) |
| `PROD_BILLING_TRIAL_DAYS` | no | `30` (default free-trial length with card on file) |
| `PROD_BILLING_PRICE_DISPLAY` | no | `$39 / property / month` (default display copy on `/billing`) |
| `PROD_GCP_REGION` | no | `us-west1` (default) |
| `PROD_GCP_SQL_INSTANCE` | no | `usali-prod` (default) |
| `PROD_GCP_AR_REPO` | no | `usali` (default) |

---

## 4. Configure Cloudflare DNS, Email Routing, and the Intake Worker

### 4a. Cloudflare DNS (`auth.mandati.ai` and `app.mandati.ai`)

1. Add the DNS record for `auth.mandati.ai` printed by `deploy_auth.sh` in
   Cloudflare DNS as **DNS-only (grey cloud)** so Cloud Run's managed TLS
   certificate can validate and issue.
2. After your first `Deploy prod` run (step 5), create the Cloud Run domain
   mapping for `app.mandati.ai` and add its record in Cloudflare DNS as
   **DNS-only (grey cloud)**:

```bash
gcloud beta run domain-mappings create \
  --service usali-app --domain app.mandati.ai \
  --project "${PROD_PROJECT}" --region us-west1

gcloud beta run domain-mappings describe --domain app.mandati.ai \
  --project "${PROD_PROJECT}" --region us-west1 \
  --format='table(status.resourceRecords[].name, status.resourceRecords[].type, status.resourceRecords[].rrdata)'
```

### 4b. Sync `usali-email-intake-secret` and deploy the Email Intake Worker

`bootstrap.sh` generated `usali-email-intake-secret` in GCP Secret Manager with
zero trailing newline. Copy that exact value into the GitHub Actions secret
`EMAIL_INTAKE_SECRET` (in the `email-intake` environment or repo secrets):

```bash
gcloud secrets versions access latest \
  --secret=usali-email-intake-secret --project="${PROD_PROJECT}"
```

Confirm Email Routing is enabled on `intake.mandati.ai` and your verified ops
fallback destination is stored in `EMAIL_INTAKE_FALLBACK` (full details in
[`../runbooks/email-intake.md`](../runbooks/email-intake.md)).

In GitHub → **Settings → Environments → `email-intake` → Environment
variables**, optionally set `EMAIL_INTAKE_URL` (the workflow already defaults
to `https://app.mandati.ai/api/intake/email` when unset). Then run:

- **Actions → Deploy email intake worker → Run workflow**

Wait until step 5 (`Deploy prod`) succeeds **before** pointing the
`intake.mandati.ai` catch-all rule at `oh-email-intake` so no mail is signed
against an unready endpoint.

---

## 5. Run the `Deploy prod` workflow

1. Go to **Actions → Deploy prod → Run workflow** (branch `main`).
2. Confirm all five phases succeed in order:
   - `[1/5]` Build `linux/amd64` image with `VITE_OIDC_AUTHORITY=https://auth.mandati.ai/realms/usali` and push to Artifact Registry.
   - `[2/5]` Deploy `usali-migrate` job (`job.prod.sh`).
   - `[3/5]` Execute `usali-migrate --wait` (`alembic upgrade head` → `usali seed-base`).
   - `[4/5]` Deploy `usali-app` serving revision (`entrypoint.prod.sh`, `USALI_ENV=prod`, zero mocks).
   - `[5/5]` Repin `usali-invite` job.
3. Map `app.mandati.ai` (step 4a) if not already mapped, wait for TLS cert
   provisioning, and verify `https://app.mandati.ai/api/health` returns `200`.
4. Now enable the Cloudflare Email Routing catch-all rule for
   `intake.mandati.ai` → **Send to a Worker** → `oh-email-intake`.

---

## 6. Dogfood signup, add both hotels, and connect OPERA night-audit email

1. **Mint your own owner invite** via the `usali-invite` job:

```bash
gcloud run jobs execute usali-invite \
  --update-env-vars USALI_INVITE_EMAIL=you@yourhotelgroup.com --wait \
  --project="${PROD_PROJECT}" --region=us-west1
```

2. Open the emailed `/signup?token=...` link on `https://app.mandati.ai`,
   verify your email OTP, create your workspace + Hotel #1 (choosing `opera` as
   PMS source — no password is required in PROD), and sign in passwordlessly
   through `https://auth.mandati.ai` via a 6-digit Email OTP.
   - Once signed in, click **Passkeys & Security** in the sidebar footer to
     register a Passkey (TouchID, FaceID, Windows Hello, or YubiKey) for
     one-tap biometric sign-in on future visits.
3. **Add Hotel #2** directly in the UI: navigate to **`/property-config`**,
   click **"+ Add Property"**, enter Hotel #2's code, display name, `opera` PMS
   source, room count, and fiscal calendar, and submit. You will be switched
   straight into Hotel #2.
4. **Mint both `intake.mandati.ai` addresses:** on `/property-config`, mint an
   email intake address for Hotel #1 and switch to Hotel #2 to mint its
   separate address. Optionally set `sender_domains` to your OPERA mail sender
   domain.
5. **Add each address as the 2nd recipient in OPERA:** in OPERA Night Audit
   Report Group / Auto-Email delivery, add each property's unique
   `<token>@intake.mandati.ai` address as an additional recipient (keep your
   existing recipient untouched so night-audit delivery is non-disruptive).
6. **Verify the first real night-audit PDF & mapping:**
   - Send a test night-audit email (or wait for tonight's run).
   - Confirm the intake event on `/property-config` reads `ingested`.
   - Open **`/coverage`** to inspect unmapped OPERA transaction codes, map any
     new codes to their USALI 12th Edition lines, and verify the P&L updates.

---

## 7. Optional: Free Intuit QuickBooks Online Sandbox setup

Test real split-host Intuit OAuth end-to-end at zero cost using an Intuit
Developer Sandbox company:

1. Sign in at [`https://developer.intuit.com`](https://developer.intuit.com)
   and create a free app with the **Accounting (`com.intuit.quickbooks.accounting`)**
   scope (Intuit provisions a free Sandbox company automatically).
2. Under **Keys & credentials (Development)**, add this exact Redirect URI:
   - `https://app.mandati.ai/api/integrations/accounting/callback`
3. Copy the **Client Secret** into GCP Secret Manager (no trailing newline) and
   grant `usali-app` access:

```bash
printf '%s' "${QBO_CLIENT_SECRET}" | gcloud secrets create usali-qbo-client-secret \
  --project="${PROD_PROJECT}" --replication-policy=user-managed \
  --locations=us-west1 --data-file=-

gcloud secrets add-iam-policy-binding usali-qbo-client-secret \
  --project="${PROD_PROJECT}" \
  --member="serviceAccount:usali-app@${PROD_PROJECT}.iam.gserviceaccount.com" \
  --role="roles/secretmanager.secretAccessor"
```

4. In the GitHub **`prod`** environment, set:
   - `PROD_QBO_BASE_URL` = `https://sandbox-quickbooks.api.intuit.com`
   - `PROD_QBO_AUTHORIZE_URL` = `https://appcenter.intuit.com/connect/oauth2`
   - `PROD_QBO_TOKEN_URL` = `https://oauth.platform.intuit.com/oauth2/v1/tokens/bearer`
   - `PROD_QBO_CLIENT_ID` = `<your Intuit Development Client ID>`
5. Re-run **Actions → Deploy prod → Run workflow**.
6. Open **`https://app.mandati.ai/integrations`**, click **Connect QuickBooks
   Online**, authorize the Sandbox company on `appcenter.intuit.com`, confirm
   the callback redirects cleanly to `/integrations` with status **Connected**,
   and run a trial sync.

*(When moving from Sandbox to a live QBO company later, swap
`PROD_QBO_BASE_URL` to `https://quickbooks.api.intuit.com`, update
`PROD_QBO_CLIENT_ID`, add a new version of `usali-qbo-client-secret` with your
Production Client Secret, and re-run `Deploy prod`.)*

---

## 8. Stripe Billing & Founder Promo Code Setup

Enable self-serve per-property subscriptions (30-day free trial with card on
file, automatic property seat sync, and 100%-off founder/pilot promo codes):

1. **Create the Product & recurring Price in Stripe** (Test Mode first, then Live):
   - Product: `Open Hospitality`
   - Pricing model: **Standard pricing**, recurring monthly, `$39.00 USD` per unit (property).
   - Copy the resulting Price ID (`price_...`).
2. **Enable the Stripe Customer Portal:**
   - In Stripe Dashboard → **Settings → Billing → Customer portal**, activate the
     portal and allow customers to update payment methods, view/download invoices,
     and cancel subscriptions.
3. **Create a 100%-off Founder / Pilot Promo Code:**
   - In **Product catalog → Coupons → Create coupon**: `100% off`, duration `Forever`
     (or `Repeating` for 6–12 months), then add a customer-facing **Promotion code**
     (e.g. `FOUNDER100`). Checkout sessions automatically set
     `allow_promotion_codes=true`, so pilot hotel owners can enter the code right on
     the $0.00 trial Checkout page.
4. **Configure the Stripe Webhook endpoint:**
   - In **Developers → Webhooks → Add endpoint**:
     - Endpoint URL: `https://app.mandati.ai/api/billing/webhook`
     - Events to listen to:
       - `checkout.session.completed`
       - `customer.subscription.created`
       - `customer.subscription.updated`
       - `customer.subscription.deleted`
       - `invoice.payment_failed`
   - Reveal and copy the webhook signing secret (`whsec_...`).
5. **Store the Stripe secrets in GCP Secret Manager** (no trailing newline) and
   grant `usali-app` read access:

```bash
printf '%s' "${STRIPE_SECRET_KEY}" | gcloud secrets create usali-stripe-secret-key \
  --project="${PROD_PROJECT}" --replication-policy=user-managed \
  --locations=us-west1 --data-file=-

printf '%s' "${STRIPE_WEBHOOK_SECRET}" | gcloud secrets create usali-stripe-webhook-secret \
  --project="${PROD_PROJECT}" --replication-policy=user-managed \
  --locations=us-west1 --data-file=-

for secret in usali-stripe-secret-key usali-stripe-webhook-secret; do
  gcloud secrets add-iam-policy-binding "${secret}" \
    --project="${PROD_PROJECT}" \
    --member="serviceAccount:usali-app@${PROD_PROJECT}.iam.gserviceaccount.com" \
    --role="roles/secretmanager.secretAccessor"
done
```

6. **Set GitHub `prod` environment variables and redeploy:**
   - `PROD_BILLING_PROVIDER` = `stripe`
   - `PROD_STRIPE_PRICE_ID` = `<your price_... ID>`
   - *(Optional)* `PROD_BILLING_TRIAL_DAYS` = `30`, `PROD_BILLING_PRICE_DISPLAY` = `$39 / property / month`
   - Re-run **Actions → Deploy prod → Run workflow** and verify `/billing` shows
     your plan, launches Checkout with the 30-day free trial ($0 due today), and
     syncs status immediately upon webhook delivery.

---

## 9. Cleanly tear down the old demo project

Once `app.mandati.ai`, `auth.mandati.ai`, and `intake.mandati.ai` are verified
end-to-end (login, multi-property config, real night-audit intake):

```bash
scripts/cloud/teardown.sh mandati-485817
```

Then remove any stale `demo.mandati.ai` DNS CNAME record in Cloudflare and
verify no billable resources remain in the old project.
