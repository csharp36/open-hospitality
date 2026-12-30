#!/usr/bin/env bash
# Hardened production deploy — MIGRATE BEFORE DEPLOY (ADR-008):
#   1. build the image (linux/amd64), push to Artifact Registry
#   2. deploy `usali-migrate` job (job.prod.sh: alembic -> usali seed-base)
#   3. EXECUTE `usali-migrate` (--wait) before shipping any serving revision
#   4. deploy `usali-app` (entrypoint.prod.sh: zero loopback mocks, USALI_ENV=prod)
#   5. repin `usali-invite` job (operator-triggered; defined here, never executed)
#
# Secrets ride --set-secrets only; the DB URL is composed in-container by
# env.sh from the password secret + the Cloud SQL socket path.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$ROOT"

PROJECT="${1:-$(gcloud config get-value project 2>/dev/null)}"
if [[ -z "${PROJECT}" || "${PROJECT}" == "(unset)" ]]; then
  echo "usage: scripts/cloud/deploy_prod.sh <project-id>" >&2
  exit 2
fi

REGION="${REGION:-us-west1}"
SQL_INSTANCE="${SQL_INSTANCE:-usali-prod}"
AR_REPO="${AR_REPO:-usali}"
BUCKET_INPUT="${BUCKET:-${PROJECT}-usali-prod-photos}"
BUCKET="${BUCKET_INPUT#gs://}"
INTAKE_HOST="${INTAKE_HOST:-intake.mandati.ai}"
AUTH_HOST="${AUTH_HOST:-auth.example.com}"
APP_HOST="${APP_HOST:-app.example.com}"

_refuse_placeholder_host() {
  local name="$1" value="$2"
  if [[ "${value}" == *.example.com ]]; then
    echo "ERROR: ${name} is still the ${value} placeholder." >&2
    echo "  Deploying with it configures a host nobody owns and breaks every login." >&2
    # Bash 3.2 compatible: avoid ${name,,} (bash 4+).
    echo "  Re-run with the real host:  ${name}=<your-host> $0 <project-id>" >&2
    exit 2
  fi
}
_refuse_placeholder_host AUTH_HOST "${AUTH_HOST}"
_refuse_placeholder_host APP_HOST "${APP_HOST}"

# Production requires a real SMTP relay: self-serve signup, invite emails,
# and email OTP cannot function with the console notifier. Fail fast before
# building an image or touching Cloud Run.
SMTP_HOST="${SMTP_HOST:-}"
if [[ -z "${SMTP_HOST}" ]]; then
  echo "ERROR: SMTP_HOST is required in prod." >&2
  echo "  Self-serve signup and email OTP require a real SMTP relay." >&2
  echo "  Re-run with:  SMTP_HOST=<smtp-host> $0 <project-id>" >&2
  exit 2
fi
SMTP_PORT="${SMTP_PORT:-587}"
SMTP_USERNAME="${SMTP_USERNAME:-apikey}"
SMTP_USERNAME_FROM_SECRET="${SMTP_USERNAME_FROM_SECRET:-}"
SMTP_FROM="${SMTP_FROM:-Open Hospitality <no-reply@${APP_HOST}>}"

# Optional real Intuit QuickBooks Online split-host OAuth configuration.
# Leave QBO_BASE_URL empty to deploy without live QBO bindings.
QBO_BASE_URL="${QBO_BASE_URL:-}"
QBO_AUTHORIZE_URL="${QBO_AUTHORIZE_URL:-https://appcenter.intuit.com/connect/oauth2}"
QBO_TOKEN_URL="${QBO_TOKEN_URL:-https://oauth.platform.intuit.com/oauth2/v1/tokens/bearer}"
QBO_CLIENT_ID="${QBO_CLIENT_ID:-}"
if [[ -n "${QBO_BASE_URL}" && -z "${QBO_CLIENT_ID}" ]]; then
  echo "ERROR: QBO_BASE_URL is set (${QBO_BASE_URL}) but QBO_CLIENT_ID is empty." >&2
  echo "  Set QBO_CLIENT_ID (and create secret 'usali-qbo-client-secret') or unset QBO_BASE_URL." >&2
  exit 2
fi

# Optional self-serve Stripe subscription billing (OH-19).
# Leave BILLING_PROVIDER empty or 'none' to deploy without Stripe bindings.
BILLING_PROVIDER="${BILLING_PROVIDER:-none}"
STRIPE_PRICE_ID="${STRIPE_PRICE_ID:-}"
STRIPE_CORE_PRICE_ID="${STRIPE_CORE_PRICE_ID:-}"
BILLING_TRIAL_DAYS="${BILLING_TRIAL_DAYS:-30}"
BILLING_PRICE_DISPLAY="${BILLING_PRICE_DISPLAY:-\$149 / property / month}"
BILLING_CORE_PRICE_DISPLAY="${BILLING_CORE_PRICE_DISPLAY:-\$49 / property / month}"
STRIPE_LOCAL_PAYMENT_METHODS_ENABLED="${STRIPE_LOCAL_PAYMENT_METHODS_ENABLED:-}"
if [[ "${BILLING_PROVIDER}" == "stripe" && -z "${STRIPE_PRICE_ID}" ]]; then
  echo "ERROR: BILLING_PROVIDER=stripe but STRIPE_PRICE_ID is empty." >&2
  echo "  Set STRIPE_PRICE_ID (and create secrets 'usali-stripe-secret-key' and 'usali-stripe-webhook-secret') or unset BILLING_PROVIDER." >&2
  exit 2
fi
for _disp_var in BILLING_PRICE_DISPLAY BILLING_CORE_PRICE_DISPLAY; do
  _disp_val="${!_disp_var}"
  if [[ "${_disp_val}" == *,* ]]; then
    echo "ERROR: ${_disp_var} must not contain commas (breaks gcloud --set-env-vars): ${_disp_val}" >&2
    exit 2
  fi
done

CLOUDSQL="${PROJECT}:${REGION}:${SQL_INSTANCE}"
APP_SA="usali-app@${PROJECT}.iam.gserviceaccount.com"
SHA="$(git rev-parse --short HEAD)"
IMAGE="${REGION}-docker.pkg.dev/${PROJECT}/${AR_REPO}/usali-app:${SHA}"

echo "== [1/5] image build + push"
if command -v node >/dev/null 2>&1; then
  node scripts/gen-release-notes.mjs
else
  echo "WARNING: node not found — shipping the committed release-notes snapshot"
fi
docker build --platform linux/amd64 \
  --build-arg "VITE_OIDC_AUTHORITY=https://${AUTH_HOST}/realms/usali" \
  --build-arg "VITE_BUILD_SHA=${SHA}" \
  -t "${IMAGE}" .
gcloud auth configure-docker "${REGION}-docker.pkg.dev" --quiet
docker push "${IMAGE}"

AUTH_URL="$(gcloud run services describe usali-auth --project "${PROJECT}" \
  --region "${REGION}" --format='value(status.url)')"

# Hardened production runtime invariants:
#   - USALI_ENV=prod turns on every fail-fast guard in Settings
#     (_refuse_dev_secrets_in_prod, HTTPS-only credential URLs, notice checks).
#   - USALI_BIOMETRIC_MATCHING_ENABLED=false keeps facial matching dark until
#     a versioned employee notice-at-collection is formally deployed.
#   - USALI_CRM_PROVIDER= (empty) disables unconfigured CRM demand adapters.
COMMON_ENV="USALI_ENV=prod"
COMMON_ENV+=",USALI_AUTH_MODE=passwordless"
COMMON_ENV+=",USALI_PII_OPENER_MODE=disabled"
COMMON_ENV+=",USALI_PII_HPKE_KEY_ID=cloud-prod-1"
COMMON_ENV+=",CLOUDSQL_INSTANCE=${CLOUDSQL}"
COMMON_ENV+=",USALI_PHOTO_STORE_GCS_BUCKET=${BUCKET}"
COMMON_ENV+=",USALI_INBOX_DIR=/tmp/usali/inbox"
COMMON_ENV+=",USALI_PROCESSED_DIR=/tmp/usali/processed"
COMMON_ENV+=",USALI_FAILED_DIR=/tmp/usali/failed"
COMMON_ENV+=",USALI_BIOMETRIC_MATCHING_ENABLED=false"
COMMON_ENV+=",USALI_CRM_PROVIDER="
COMMON_ENV+=",USALI_KC_ADMIN_BASE_URL=${AUTH_URL}"
COMMON_ENV+=",USALI_EMAIL_INTAKE_DOMAIN=${INTAKE_HOST}"
COMMON_ENV+=",USALI_PUBLIC_BASE_URL=https://${APP_HOST}"
COMMON_ENV+=",USALI_NOTIFIER=smtp"
COMMON_ENV+=",USALI_SMTP_HOST=${SMTP_HOST}"
COMMON_ENV+=",USALI_SMTP_PORT=${SMTP_PORT}"
COMMON_ENV+=",USALI_SMTP_FROM=${SMTP_FROM}"

SMTP_SECRET=",USALI_SMTP_PASSWORD=usali-smtp-password:latest"
if [[ "${SMTP_USERNAME_FROM_SECRET}" == "true" ]]; then
  SMTP_SECRET+=",USALI_SMTP_USERNAME=usali-smtp-password:latest"
else
  COMMON_ENV+=",USALI_SMTP_USERNAME=${SMTP_USERNAME}"
fi

# USALI_EMAIL_INTAKE_SECRET rides SHARED_SECRETS because USALI_ENV=prod
# refuses the committed dev default at Settings() construction time in
# every process (serving revision, migrate job, and invite job).
SHARED_SECRETS="USALI_PII_HPKE_PRIVATE_KEY=usali-hpke-private-key:latest"
SHARED_SECRETS+=",USALI_FIELD_ENCRYPTION_KEY=usali-field-encryption-key:latest"
SHARED_SECRETS+=",USALI_KC_ADMIN_CLIENT_SECRET=usali-admin-client-secret:latest"
SHARED_SECRETS+=",USALI_EMAIL_INTAKE_SECRET=usali-email-intake-secret:latest"

# The migrate and invite jobs connect as the owner role (alembic owns DDL);
# the serving revision connects as the RLS-bound app role (usali_app) and
# mounts the least-privilege provisioner role password for signup /complete.
JOB_SECRETS="USALI_DB_PASSWORD=usali-db-password:latest,${SHARED_SECRETS}${SMTP_SECRET}"
APP_SECRETS="USALI_DB_PASSWORD=usali-app-db-password:latest,${SHARED_SECRETS}${SMTP_SECRET}"
APP_SECRETS+=",USALI_PROVISIONER_DB_PASSWORD=usali-provisioner-db-password:latest"

APP_ENV="${COMMON_ENV},USALI_DB_USER=usali_app,USALI_OIDC_ISSUER=https://${AUTH_HOST}/realms/usali,USALI_OIDC_JWKS_URL=${AUTH_URL}/realms/usali/protocol/openid-connect/certs"

# Optional AI Copilot & Morning Briefing Gemini binding (serving revision only).
LLM_PROVIDER="${LLM_PROVIDER:-}"
LLM_MODEL="${LLM_MODEL:-gemini-3.5-flash-lite}"
if [[ "${LLM_PROVIDER}" == "gemini" ]]; then
  APP_ENV+=",USALI_LLM_PROVIDER=gemini,USALI_LLM_MODEL=${LLM_MODEL}"
  APP_SECRETS+=",USALI_LLM_API_KEY=usali-gemini-api-key:latest"
  echo "AI Copilot: binding live Gemini (${LLM_MODEL}) from Secret Manager (usali-gemini-api-key)"
else
  APP_ENV+=",USALI_LLM_PROVIDER=deterministic"
  echo "AI Copilot: deterministic mode (set LLM_PROVIDER=gemini to bind usali-gemini-api-key)"
fi

# Optional Intuit QBO binding (serving revision only).
if [[ -n "${QBO_BASE_URL}" ]]; then
  APP_ENV+=",USALI_QBO_BASE_URL=${QBO_BASE_URL}"
  APP_ENV+=",USALI_QBO_AUTHORIZE_URL=${QBO_AUTHORIZE_URL}"
  APP_ENV+=",USALI_QBO_TOKEN_URL=${QBO_TOKEN_URL}"
  APP_ENV+=",USALI_QBO_CLIENT_ID=${QBO_CLIENT_ID}"
  APP_SECRETS+=",USALI_QBO_CLIENT_SECRET=usali-qbo-client-secret:latest"
  echo "QuickBooks Online: binding ${QBO_BASE_URL} (token host: ${QBO_TOKEN_URL})"
fi

# Optional Stripe billing binding (serving revision only).
if [[ "${BILLING_PROVIDER}" == "stripe" ]]; then
  APP_ENV+=",USALI_BILLING_PROVIDER=stripe"
  APP_ENV+=",USALI_STRIPE_PRICE_ID=${STRIPE_PRICE_ID}"
  if [[ -n "${STRIPE_CORE_PRICE_ID}" ]]; then
    APP_ENV+=",USALI_STRIPE_CORE_PRICE_ID=${STRIPE_CORE_PRICE_ID}"
  fi
  APP_ENV+=",USALI_BILLING_TRIAL_DAYS=${BILLING_TRIAL_DAYS}"
  APP_ENV+=",USALI_BILLING_PRICE_DISPLAY=${BILLING_PRICE_DISPLAY}"
  APP_ENV+=",USALI_BILLING_CORE_PRICE_DISPLAY=${BILLING_CORE_PRICE_DISPLAY}"
  if [[ -n "${STRIPE_LOCAL_PAYMENT_METHODS_ENABLED}" ]]; then
    APP_ENV+=",USALI_STRIPE_LOCAL_PAYMENT_METHODS_ENABLED=${STRIPE_LOCAL_PAYMENT_METHODS_ENABLED}"
  fi
  APP_SECRETS+=",USALI_STRIPE_SECRET_KEY=usali-stripe-secret-key:latest"
  APP_SECRETS+=",USALI_STRIPE_WEBHOOK_SECRET=usali-stripe-webhook-secret:latest"
  echo "Stripe Billing: binding price ${STRIPE_PRICE_ID} (${BILLING_TRIAL_DAYS}-day trial) from Secret Manager"
else
  APP_ENV+=",USALI_BILLING_PROVIDER=none"
  echo "Stripe Billing: disabled (set BILLING_PROVIDER=stripe and STRIPE_PRICE_ID to enable)"
fi

echo "== [2/5] migrate job (alembic upgrade head -> usali seed-base)"
gcloud run jobs deploy usali-migrate \
  --image "${IMAGE}" \
  --command "/app/scripts/cloud/job.prod.sh" \
  --set-cloudsql-instances "${CLOUDSQL}" \
  --set-env-vars "${COMMON_ENV}" \
  --set-secrets "${JOB_SECRETS}" \
  --service-account "${APP_SA}" \
  --memory 2Gi --cpu 2 --task-timeout 15m --max-retries 0 \
  --project "${PROJECT}" --region "${REGION}"

echo "== [3/5] executing migrate job"
gcloud run jobs execute usali-migrate --wait \
  --project "${PROJECT}" --region "${REGION}"

echo "== [4/5] deploying serving revision (entrypoint.prod.sh, USALI_ENV=prod)"
gcloud run deploy usali-app \
  --image "${IMAGE}" \
  --command "/app/scripts/cloud/entrypoint.prod.sh" \
  --allow-unauthenticated \
  --service-account "${APP_SA}" \
  --set-cloudsql-instances "${CLOUDSQL}" \
  --set-env-vars "${APP_ENV}" \
  --set-secrets "${APP_SECRETS}" \
  --memory 2Gi --cpu 2 --cpu-boost \
  --min-instances 0 --max-instances 4 --concurrency 40 \
  --port 8080 \
  --project "${PROJECT}" --region "${REGION}"

echo "== [5/5] invite job (operator-triggered; DEFINED here, not executed)"
gcloud run jobs deploy usali-invite \
  --image "${IMAGE}" \
  --command "/app/scripts/cloud/invite_job.sh" \
  --set-cloudsql-instances "${CLOUDSQL}" \
  --set-env-vars "${COMMON_ENV},USALI_INVITE_EMAIL=placeholder@example.com" \
  --set-secrets "${JOB_SECRETS}" \
  --service-account "${APP_SA}" \
  --max-retries 0 \
  --project "${PROJECT}" --region "${REGION}"

URL="$(gcloud run services describe usali-app --project "${PROJECT}" \
  --region "${REGION}" --format='value(status.url)')"
echo
echo "Deployed PROD: ${URL} (public host: https://${APP_HOST})"
echo "Invite:        gcloud run jobs execute usali-invite --update-env-vars USALI_INVITE_EMAIL=<owner-email> --wait --project ${PROJECT} --region ${REGION}"
