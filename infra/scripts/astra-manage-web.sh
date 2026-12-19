#!/usr/bin/env bash
set -euo pipefail

if [[ $# -eq 0 ]]; then
  cat >&2 <<'EOF'
Usage: infra/scripts/astra-manage-web.sh <manage.py args...>

Examples:
  infra/scripts/astra-manage-web.sh help membership_request_repair
  infra/scripts/astra-manage-web.sh membership_request_repair --request-id 232 --reset-to-pending --dry-run
  infra/scripts/astra-manage-web.sh maintenance_shell
EOF
  exit 1
fi

if [[ -n "${ASTRA_COMPOSE_COMMAND:-}" ]]; then
  # Dev override: run through compose, e.g. ASTRA_COMPOSE_COMMAND="podman-compose".
  REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
  cd "$REPO_ROOT"
  read -r -a COMPOSE_CMD <<<"${ASTRA_COMPOSE_COMMAND}"
  exec "${COMPOSE_CMD[@]}" exec -T web python manage.py "$@"
fi

# Production has no compose project: the app runs as the container astra-app-1 (same path as
# astra-send-queued-mail.service).
exec podman exec -i astra-app-1 python astra_app/manage.py "$@"