#!/usr/bin/env bash
# Production migrate job entrypoint: schema migrations followed by the
# idempotent USALI base reference seed (schedules + global PMS mapping
# dictionaries only — zero synthetic tenants, properties, or financials).
set -euo pipefail
# shellcheck disable=SC1091 # Runtime-relative path; env.sh is checked separately.
source "$(dirname "${BASH_SOURCE[0]}")/env.sh"

alembic upgrade head
usali seed-base
