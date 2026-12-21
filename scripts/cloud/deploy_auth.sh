#!/usr/bin/env bash
# K3: build + deploy the auth service (Keycloak) and map its hostname.
#   1. generate the CLOUD realm (credentials stripped — make_cloud_realm)
#   2. build the image from a TEMP context (official KC + realm only)
#   3. push to Artifact Registry, `gcloud run services replace` the spec
#   4. wait for OIDC discovery on the run.app URL
#   5. configure_auth.py — client secret + persona passwords from
#      Secret Manager (the realm imported credential-free)
#   6. domain-map auth.example.com and print the Cloudflare records
#      (DNS-only / grey cloud — the runbook's standing rule)
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$ROOT"

PROJECT="${1:-$(gcloud config get-value project 2>/dev/null)}"
if [[ -z "${PROJECT}" || "${PROJECT}" == "(unset)" ]]; then
  echo "usage: scripts/cloud/deploy_auth.sh <project-id>" >&2
  exit 2
fi
ENV_MODE="${ENV_MODE:-demo}"
if [[ "${ENV_MODE}" != "demo" && "${ENV_MODE}" != "prod" ]]; then
  echo "ERROR: ENV_MODE must be 'demo' or 'prod' (got '${ENV_MODE}')" >&2
  exit 2
fi
REGION="${REGION:-us-west1}"
if [[ "${ENV_MODE}" == "prod" ]]; then
  SQL_INSTANCE="${SQL_INSTANCE:-usali-prod}"
  APP_HOST="${APP_HOST:-app.example.com}"
else
  SQL_INSTANCE="${SQL_INSTANCE:-usali-demo}"
  APP_HOST="${APP_HOST:-demo.example.com}"
fi
AR_REPO="${AR_REPO:-usali}"
AUTH_HOST="${AUTH_HOST:-auth.example.com}"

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
_refuse_placeholder_host AUTH_HOST "${AUTH_HOST}"
if [[ "${ENV_MODE}" == "prod" ]]; then
  _refuse_placeholder_host APP_HOST "${APP_HOST}"
fi
IMAGE="${REGION}-docker.pkg.dev/${PROJECT}/${AR_REPO}/usali-auth:$(git rev-parse --short HEAD)"

echo "== [1/6] cloud realm (ENV_MODE=${ENV_MODE}; credentials stripped)"
BUILD="$(mktemp -d)"
if [[ "${ENV_MODE}" == "prod" ]]; then
  uv run python scripts/cloud/make_cloud_realm.py \
    --app-host "https://${APP_HOST}" \
    --auth-host "https://${AUTH_HOST}" \
    --prod \
    --out "${BUILD}/realm-usali-cloud.json"
else
  uv run python scripts/cloud/make_cloud_realm.py \
    --app-host "https://${APP_HOST}" --out "${BUILD}/realm-usali-cloud.json"
fi
cp scripts/cloud/keycloak.Dockerfile "${BUILD}/Dockerfile"
# The login theme and first-party Email OTP SPI travel into the temp build context.
cp -R scripts/cloud/keycloak-theme/open-hospitality "${BUILD}/open-hospitality"
cp -R scripts/cloud/keycloak-spi "${BUILD}/keycloak-spi"

echo "== [2/6] image build (linux/amd64 — Cloud Run's platform)"
docker build --platform linux/amd64 -t "${IMAGE}" "${BUILD}"

echo "== [3/6] push + deploy"
gcloud auth configure-docker "${REGION}-docker.pkg.dev" --quiet
docker push "${IMAGE}"
sed -e "s|@IMAGE@|${IMAGE}|g" \
    -e "s|@PROJECT@|${PROJECT}|g" \
    -e "s|@REGION@|${REGION}|g" \
    -e "s|@SQL_INSTANCE@|${SQL_INSTANCE}|g" \
    -e "s|@AUTH_HOST@|${AUTH_HOST}|g" \
  scripts/cloud/auth-service.yaml.tmpl |
  gcloud run services replace - --project "${PROJECT}" --region "${REGION}"

# `services replace` ships the revision but grants nobody the door:
# the auth service is a PUBLIC OIDC issuer (browsers redirect to it),
# so allUsers gets run.invoker — authentication happens in Keycloak,
# not at Cloud Run's edge.
gcloud run services add-iam-policy-binding usali-auth \
  --member="allUsers" --role="roles/run.invoker" \
  --project "${PROJECT}" --region "${REGION}" >/dev/null

URL="$(gcloud run services describe usali-auth --project "${PROJECT}" \
  --region "${REGION}" --format='value(status.url)')"

echo "== [4/6] waiting for OIDC discovery at ${URL}"
for _ in $(seq 60); do
  if curl -fsS -o /dev/null "${URL}/realms/usali/.well-known/openid-configuration"; then
    break
  fi
  sleep 5
done
curl -fsS "${URL}/realms/usali/.well-known/openid-configuration" >/dev/null ||
  { echo "ERROR: discovery never came up at ${URL}" >&2; exit 1; }

if [[ "${ENV_MODE}" == "prod" ]]; then
  echo "== [5/6] credential pass (prod: client secret + runtime roles + theme + optional SMTP)"
  SMTP_HOST="${SMTP_HOST:-}"
  SMTP_PORT="${SMTP_PORT:-587}"
  SMTP_FROM="${SMTP_FROM:-}"
  SMTP_USERNAME="${SMTP_USERNAME:-}"
  SMTP_USERNAME_FROM_SECRET="${SMTP_USERNAME_FROM_SECRET:-}"
  CONFIGURE_ARGS=(--project "${PROJECT}" --auth-url "${URL}" --prod)
  if [[ -n "${SMTP_HOST}" ]]; then
    CONFIGURE_ARGS+=(--smtp-host "${SMTP_HOST}" --smtp-port "${SMTP_PORT}")
    if [[ -n "${SMTP_FROM}" ]]; then
      CONFIGURE_ARGS+=(--smtp-from "${SMTP_FROM}")
    fi
    if [[ "${SMTP_USERNAME_FROM_SECRET}" == "true" ]]; then
      CONFIGURE_ARGS+=(--smtp-username-from-secret)
    elif [[ -n "${SMTP_USERNAME}" ]]; then
      CONFIGURE_ARGS+=(--smtp-username "${SMTP_USERNAME}")
    fi
  fi
  uv run python scripts/cloud/configure_auth.py "${CONFIGURE_ARGS[@]}"
else
  echo "== [5/6] credential pass (client secret + persona passwords)"
  uv run python scripts/cloud/configure_auth.py \
    --project "${PROJECT}" --auth-url "${URL}"
fi

echo "== [6/6] domain mapping (${AUTH_HOST})"
if ! gcloud beta run domain-mappings describe --domain "${AUTH_HOST}" \
  --project "${PROJECT}" --region "${REGION}" >/dev/null 2>&1; then
  gcloud beta run domain-mappings create --service usali-auth \
    --domain "${AUTH_HOST}" --project "${PROJECT}" --region "${REGION}"
fi
echo
echo "Cloudflare records for ${AUTH_HOST} (DNS-ONLY / grey cloud — the"
echo "managed cert provisions through the unproxied record):"
gcloud beta run domain-mappings describe --domain "${AUTH_HOST}" \
  --project "${PROJECT}" --region "${REGION}" \
  --format='table(status.resourceRecords[].name, status.resourceRecords[].type, status.resourceRecords[].rrdata)'
echo
echo "Deployed: ${URL} (issuer fixed to https://${AUTH_HOST})"
