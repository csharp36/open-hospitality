#!/usr/bin/env bash
# K4: build + ship the app — MIGRATE BEFORE DEPLOY (the repo standard):
#   1. build the K1 image (linux/amd64), push to Artifact Registry
#   2. deploy + EXECUTE the migrate-seed job (alembic -> fictitious
#      seed; sentinel-guarded, re-runs no-op)
#   3. deploy the serving revision (scale-to-zero, capped)
# Secrets ride --set-secrets only; the DB URL is composed in-container
# by env.sh from the password secret + the Cloud SQL socket path.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$ROOT"

PROJECT="${1:-$(gcloud config get-value project 2>/dev/null)}"
if [[ -z "${PROJECT}" || "${PROJECT}" == "(unset)" ]]; then
  echo "usage: scripts/cloud/deploy_app.sh <project-id>" >&2
  exit 2
fi
REGION="${REGION:-us-west1}"
SQL_INSTANCE="${SQL_INSTANCE:-usali-demo}"
AR_REPO="${AR_REPO:-usali}"
AUTH_HOST="${AUTH_HOST:-auth.example.com}"
# The public app host — what /signup invite links point at (D-B4). The
# serving app builds its own absolute URLs from request headers
# (--proxy-headers), but the invite CLI has no request context, so the
# invite job needs this explicitly. Placeholder here; the deploy workflow
# supplies the real host (DEMO_APP_HOST=demo.mandati.ai).
APP_HOST="${APP_HOST:-app.example.com}"
# The subdomain every property's intake address is minted under (OH-23). Unlike
# AUTH_HOST and APP_HOST this defaults to the REAL host rather than an
# *.example.com placeholder, so `_refuse_placeholder_host` below would never
# fire on it and is deliberately not called: the value is not a credential and
# not a host anyone logs in to, and the Cloudflare side of it
# (docs/runbooks/email-intake.md) is committed to this same subdomain. Override
# it when the Email Routing subdomain is not this one — it must match what
# Email Routing is enabled on, or every message resolves to no address.
INTAKE_HOST="${INTAKE_HOST:-intake.mandati.ai}"

# The *.example.com defaults are what an open-core repo can commit -- they are
# NOT something that can be deployed. Refuse rather than default into them.
#
# Unset, AUTH_HOST silently becomes Keycloak's own hostname, so the realm issues
# tokens for https://auth.example.com and EVERY login breaks: oidc-client follows
# the DISCOVERY DOCUMENT, not its configured authority, so the SPA redirects to a
# domain nobody owns. Meanwhile the app still validates USALI_OIDC_ISSUER against
# the real host, so even a reachable login would fail token validation.
#
# What made this expensive on 2026-08-25 is where it surfaced: the only visible
# signal was a domain-mapping error in the LAST step, long after the damage, and
# it reads as cosmetic. Fail at the top instead, naming the fix.
_refuse_placeholder_host() {
  local name="$1" value="$2"
  if [[ "${value}" == *.example.com ]]; then
    echo "ERROR: ${name} is still the ${value} placeholder." >&2
    echo "  Deploying with it configures a host nobody owns and breaks every login." >&2
    # No ${name,,} here: lowercase expansion is bash 4+, and macOS ships 3.2 --
    # it would fail INSIDE the error path and mangle the one message that helps.
    echo "  Re-run with the real host:  ${name}=<your-host> $0 <project-id>" >&2
    exit 2
  fi
}
# Both matter here: AUTH_HOST is baked into the SPA bundle as VITE_OIDC_AUTHORITY
# and into USALI_OIDC_ISSUER; APP_HOST is the host every signup link points at.
_refuse_placeholder_host AUTH_HOST "${AUTH_HOST}"
_refuse_placeholder_host APP_HOST "${APP_HOST}"
# Email delivery (B2). Self-serve signup is only reachable by a stranger if the
# invite link and the verification code can actually be sent, so this is what
# turns POST /api/signup/request from a 502 into a working front door.
#
# Vendor-neutral on purpose: SendGrid, Mailgun, Postmark, SES and a self-hosted
# MTA all speak submission, so choosing one is these three values plus a secret,
# not a code change. Leave SMTP_HOST empty and the deploy keeps the console
# notifier it has always used -- nothing breaks, but nothing is delivered
# either, and /api/signup/request answers 502 by design rather than minting
# invites nobody can reach.
SMTP_HOST="${SMTP_HOST:-}"
SMTP_PORT="${SMTP_PORT:-587}"
SMTP_USERNAME="${SMTP_USERNAME:-apikey}"
# Some relays use ONE credential for both SMTP fields -- Postmark's Server API
# Token is the username as well as the password. For those, the username is a
# secret, and a plaintext repo Variable (echoed into the deploy log by
# --set-env-vars) is the wrong home for it. Set this true and the SAME Secret
# Manager secret is mounted into both env vars instead, so the token never
# leaves GCP. Leave it unset for SendGrid-shaped relays, whose username is a
# fixed non-secret string.
SMTP_USERNAME_FROM_SECRET="${SMTP_USERNAME_FROM_SECRET:-}"
# The From address. Must be one the relay is authorised to send for (SPF/DKIM),
# or the mail is accepted here and silently dropped or junked downstream.
SMTP_FROM="${SMTP_FROM:-Open Hospitality <no-reply@${APP_HOST}>}"
CLOUDSQL="${PROJECT}:${REGION}:${SQL_INSTANCE}"
BUCKET="${PROJECT}-usali-demo-photos"
APP_SA="usali-app@${PROJECT}.iam.gserviceaccount.com"
SHA="$(git rev-parse --short HEAD)"
IMAGE="${REGION}-docker.pkg.dev/${PROJECT}/${AR_REPO}/usali-app:${SHA}"

echo "== [1/5] image build + push"
# Refresh the baked release notes from the FULL history of the ref being
# deployed (the deploy workflow checks out with fetch-depth 0). A snapshot is
# committed for local/CI builds without git; this keeps the deployed bundle's
# notes current with what actually shipped. The frontend build stage copies
# frontend/, so the regenerated file rides into the image.
if command -v node >/dev/null 2>&1; then
  node scripts/gen-release-notes.mjs
else
  echo "WARNING: node not found — shipping the committed release-notes snapshot"
fi
# The SPA's OIDC authority is baked at build time (frontend/src/auth/oidc.ts
# reads import.meta.env.VITE_OIDC_AUTHORITY; the Dockerfile ARG only carries a
# placeholder default). Feed it the SAME ${AUTH_HOST} the backend issuer uses
# below (step 4) so the frontend and API agree on the Keycloak realm — without
# this the deployed SPA points at the Dockerfile's placeholder host and login
# breaks.
docker build --platform linux/amd64 \
  --build-arg "VITE_OIDC_AUTHORITY=https://${AUTH_HOST}/realms/usali" \
  --build-arg "VITE_BUILD_SHA=${SHA}" \
  -t "${IMAGE}" .
gcloud auth configure-docker "${REGION}-docker.pkg.dev" --quiet
docker push "${IMAGE}"

AUTH_URL="$(gcloud run services describe usali-auth --project "${PROJECT}" \
  --region "${REGION}" --format='value(status.url)')"

# Shared by the job and the service: same field key, same HPKE key,
# same bucket — the job WRITES what the service must READ.
#
# NOTE, DELIBERATE (2026-08-31): `USALI_ENV` is NOT set here, so `Settings.env`
# stays at its "dev" default and `config._refuse_dev_secrets_in_prod` — every
# production fail-fast, including the committed-dev-key refusal and the
# HTTPS-only check on credential URLs — does not run on this deployment.
#
# That is accepted while this is the demo: the guard would only refuse things
# already accepted here (loopback mock endpoints, `USALI_CRM_PROVIDER=delphi`
# with no key). It is safe TODAY only because the real
# `USALI_FIELD_ENCRYPTION_KEY` is bound from Secret Manager below — drop that
# binding and the app boots on the key committed to a public repo, from which
# the OAuth state-signing key is derived, and NOTHING shouts.
#
# **When a real cert/staging/prod environment appears, set USALI_ENV=prod
# there.** Absence looks exactly like a working dev deploy, so nothing will
# remind you — this comment is the reminder. `is_production` treats any
# unrecognised value as production, so a typo fails closed; only ABSENCE
# fails open.
AUTH_MODE="${AUTH_MODE:-password}"
DEMO_ADMIN_EMAIL="${DEMO_ADMIN_EMAIL:-}"
COMMON_ENV="USALI_PII_HPKE_KEY_ID=cloud-demo-1"
COMMON_ENV+=",USALI_AUTH_MODE=${AUTH_MODE}"
if [[ -n "${DEMO_ADMIN_EMAIL}" ]]; then
  COMMON_ENV+=",USALI_DEMO_ADMIN_EMAIL=${DEMO_ADMIN_EMAIL}"
fi
COMMON_ENV+=",CLOUDSQL_INSTANCE=${CLOUDSQL}"
COMMON_ENV+=",USALI_PHOTO_STORE_GCS_BUCKET=${BUCKET}"
COMMON_ENV+=",USALI_BIOMETRIC_MATCHING_ENABLED=true"
COMMON_ENV+=",USALI_CRM_PROVIDER=delphi"
COMMON_ENV+=",USALI_KC_ADMIN_BASE_URL=${AUTH_URL}"
# OH-23: the domain every property's intake address is minted under. It is a
# ROUTING value, not a secret — `intake_api._resolve_address` compares the
# envelope recipient's domain against it, so an address at any other domain
# resolves nothing. The Cloudflare Email Routing side of it is
# docs/runbooks/email-intake.md; the two must name the same subdomain.
COMMON_ENV+=",USALI_EMAIL_INTAKE_DOMAIN=${INTAKE_HOST}"
# Both the serving revision (signup request + OTP) and the invite job send mail,
# so the notifier config is shared. `notifier_from_settings` REFUSES to build an
# smtp notifier without a host and a From, which is why this is all-or-nothing:
# a half-set SMTP_* fails the revision at startup instead of at the first owner
# who asks for a link.
if [[ -n "${SMTP_HOST}" ]]; then
  COMMON_ENV+=",USALI_NOTIFIER=smtp"
  COMMON_ENV+=",USALI_SMTP_HOST=${SMTP_HOST}"
  COMMON_ENV+=",USALI_SMTP_PORT=${SMTP_PORT}"
  COMMON_ENV+=",USALI_SMTP_FROM=${SMTP_FROM}"
  SMTP_SECRET=",USALI_SMTP_PASSWORD=usali-smtp-password:latest"
  if [[ "${SMTP_USERNAME_FROM_SECRET}" == "true" ]]; then
    # One credential, two fields. Cloud Run mounts a single secret into as many
    # env vars as you name, so this needs no second secret and no new value.
    SMTP_SECRET+=",USALI_SMTP_USERNAME=usali-smtp-password:latest"
  else
    COMMON_ENV+=",USALI_SMTP_USERNAME=${SMTP_USERNAME}"
  fi
else
  echo "NOTE: SMTP_HOST unset -- deploying with the console notifier."
  echo "      Self-serve signup will 502 and invite links will only reach the logs."
  SMTP_SECRET=""
fi
SHARED_SECRETS="USALI_PII_HPKE_PRIVATE_KEY=usali-hpke-private-key:latest"
SHARED_SECRETS+=",USALI_FIELD_ENCRYPTION_KEY=usali-field-encryption-key:latest"
SHARED_SECRETS+=",USALI_KC_ADMIN_CLIENT_SECRET=usali-admin-client-secret:latest"
# The DB identity is where the job and the service part ways (L2): the
# job (alembic + seed) KEEPS the owner role — migrations own the schema,
# and FORCE RLS still confines the owner at query time — while the
# SERVING revision connects as the RLS-bound app role (usali_app: no
# BYPASSRLS, not the table owner), so the DB wall applies to every
# tenant-facing request. env.sh composes the same URL shape from
# USALI_DB_USER (owner default) + USALI_DB_PASSWORD.
JOB_SECRETS="USALI_DB_PASSWORD=usali-db-password:latest,${SHARED_SECRETS}${SMTP_SECRET}"
APP_SECRETS="USALI_DB_PASSWORD=usali-app-db-password:latest,${SHARED_SECRETS}${SMTP_SECRET}"
# D-B7: the SERVING revision (not the job) opens the provisioner session
# for signup /complete, so it alone mounts the provisioner password — a
# strong secret in place of config.py's dev default.
APP_SECRETS+=",USALI_PROVISIONER_DB_PASSWORD=usali-provisioner-db-password:latest"
# OH-23 (D-OH23.2): the HMAC the Cloudflare Email Worker signs every emailed
# night audit with. The SERVING revision alone — the migrate job runs no HTTP
# surface, so it has no webhook to authenticate.
#
# ONE VALUE IN TWO PLACES. The same string is the GitHub secret
# EMAIL_INTAKE_SECRET, which .github/workflows/deploy-email-intake.yml puts
# into the worker as INTAKE_SECRET. Rotate one without the other and every
# message 401s and piles up in the ops fallback mailbox, unredacted. The
# rotation order is in docs/runbooks/email-intake.md.
#
# A TRAILING NEWLINE ONLY BITES ON THIS SIDE. `wrangler secret put` trims
# trailing whitespace off stdin, and Secret Manager does not trim anything —
# so `echo` into `gcloud secrets versions add` stores a value the worker will
# never send, and every message 401s with nothing in any log to say why.
# Create versions with `printf '%s'`; the runbook spells the command out.
#
# CREATE THE SECRET BEFORE USALI_ENV=prod IS EVER TURNED ON.
# `config._DEV_DEFAULT_SECRETS` lists `email_intake_secret`, and
# `config._refuse_dev_secrets_in_prod` is where the committed dev default is
# refused — but that guard runs only when USALI_ENV=prod, which this script
# deliberately does not set (see the note at the top of COMMON_ENV above).
# So on this deployment nothing in the APP shouts about a missing secret: the
# only thing standing between an absent `usali-email-intake-secret` and an app
# happily signing against a public default is this --set-secrets line failing
# at `gcloud run deploy`. The day a real environment sets USALI_ENV=prod, that
# guard turns the same absence into a refusal to start — which is a much worse
# day to discover the secret was never created.
APP_SECRETS+=",USALI_EMAIL_INTAKE_SECRET=usali-email-intake-secret:latest"

# OH-21 / OH-12: AI Copilot & Morning Briefing LLM provider (serving revision
# only — the migrate/invite jobs never call an LLM). Mirrors SMTP_HOST: the
# deploy SA (`usali-deployer`) holds no Secret Manager read IAM, so opt-in is
# driven by the non-secret `LLM_PROVIDER=gemini` env var (GitHub repo variable
# `DEMO_LLM_PROVIDER`) plus the `usali-gemini-api-key` secret mounted for
# `usali-app`. Unset -> deploys cleanly in deterministic mode.
LLM_PROVIDER="${LLM_PROVIDER:-}"
LLM_MODEL="${LLM_MODEL:-gemini-3.5-flash-lite}"
APP_ENV="${COMMON_ENV},USALI_PUBLIC_BASE_URL=https://${APP_HOST},USALI_OIDC_ISSUER=https://${AUTH_HOST}/realms/usali,USALI_OIDC_JWKS_URL=${AUTH_URL}/realms/usali/protocol/openid-connect/certs"
if [[ "${LLM_PROVIDER}" == "gemini" ]]; then
  APP_ENV+=",USALI_LLM_PROVIDER=gemini,USALI_LLM_MODEL=${LLM_MODEL}"
  APP_SECRETS+=",USALI_LLM_API_KEY=usali-gemini-api-key:latest"
  echo "AI Copilot: binding live Gemini (${LLM_MODEL}) from Secret Manager (usali-gemini-api-key)"
else
  APP_ENV+=",USALI_LLM_PROVIDER=deterministic"
  echo "NOTE: LLM_PROVIDER unset -- deploying AI Copilot in deterministic mode."
  echo "      To enable live Gemini prose, create 'usali-gemini-api-key' in Secret Manager,"
  echo "      grant roles/secretmanager.secretAccessor to ${APP_SA}, and set DEMO_LLM_PROVIDER=gemini."
fi

echo "== [2/5] migrate-seed job (migrate BEFORE deploy)"
gcloud run jobs deploy usali-migrate-seed \
  --image "${IMAGE}" \
  --command "/app/scripts/cloud/job.sh" \
  --set-cloudsql-instances "${CLOUDSQL}" \
  --set-env-vars "${COMMON_ENV}" \
  --set-secrets "${JOB_SECRETS}" \
  --service-account "${APP_SA}" \
  --memory 2Gi --cpu 2 --task-timeout 25m --max-retries 0 \
  --project "${PROJECT}" --region "${REGION}"

echo "== [3/5] executing the job"
gcloud run jobs execute usali-migrate-seed --wait \
  --project "${PROJECT}" --region "${REGION}"

echo "== [4/5] the serving revision"
gcloud run deploy usali-app \
  --image "${IMAGE}" \
  --allow-unauthenticated \
  --service-account "${APP_SA}" \
  --set-cloudsql-instances "${CLOUDSQL}" \
  --set-env-vars "${APP_ENV},USALI_DB_USER=usali_app" \
  --set-secrets "${APP_SECRETS}" \
  --memory 2Gi --cpu 2 --cpu-boost \
  --min-instances 0 --max-instances 2 --concurrency 40 \
  --port 8080 \
  --project "${PROJECT}" --region "${REGION}"

echo "== [5/5] invite job (operator-triggered; DEFINED here, not executed)"
# Invite origination stays the `usali invite` CLI (D-B4 — no platform-admin
# HTTP surface), wrapped in a job so it reaches Cloud SQL. Repinned to this
# deploy's ${IMAGE} so links never come from a stale build. The owner role
# (job default) can insert the invite row; USALI_PUBLIC_BASE_URL sets the
# link host; USALI_INVITE_EMAIL is a placeholder overridden per execution:
#   gcloud run jobs execute usali-invite \
#     --update-env-vars USALI_INVITE_EMAIL=owner@hotel.com --wait ...
gcloud run jobs deploy usali-invite \
  --image "${IMAGE}" \
  --command "/app/scripts/cloud/invite_job.sh" \
  --set-cloudsql-instances "${CLOUDSQL}" \
  --set-env-vars "${COMMON_ENV},USALI_PUBLIC_BASE_URL=https://${APP_HOST},USALI_INVITE_EMAIL=placeholder@example.com" \
  --set-secrets "${JOB_SECRETS}" \
  --service-account "${APP_SA}" \
  --max-retries 0 \
  --project "${PROJECT}" --region "${REGION}"

URL="$(gcloud run services describe usali-app --project "${PROJECT}" \
  --region "${REGION}" --format='value(status.url)')"
echo
echo "Deployed: ${URL}"
echo "Invite:   gcloud run jobs execute usali-invite --update-env-vars USALI_INVITE_EMAIL=<owner-email> --wait --project ${PROJECT} --region ${REGION}"
echo "Smoke:    scripts/cloud/smoke_cloud.sh ${PROJECT}"
