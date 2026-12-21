#!/usr/bin/env bash
# Production serving-container entrypoint: API + SPA only, zero synthetic sidecars.
# Cloud Run injects PORT; 0.0.0.0 binds container ingress; --proxy-headers
# trusts Cloud Run's TLS-terminating X-Forwarded-* headers so server-generated
# absolute URLs speak https://.
set -euo pipefail
# shellcheck disable=SC1091 # Runtime-relative path; env.sh is checked separately.
source "$(dirname "${BASH_SOURCE[0]}")/env.sh"

exec usali serve --host 0.0.0.0 --port "${PORT:-8080}" --proxy-headers
