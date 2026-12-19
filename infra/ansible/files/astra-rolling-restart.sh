#!/usr/bin/env bash
# Restart astra-app@1, wait until it answers /readyz, then restart astra-app@2.
# Shared by deploy-prod.sh, rollback-prod.sh and the Ansible app-restart handler so the
# site never has both instances down at once. Caddy is deliberately left alone.
set -euo pipefail

# shellcheck source=astra-deploy-lib.sh
source "$(dirname "$0")/astra-deploy-lib.sh"

PUBLIC_BASE_URL=$(env_value "$ENV_FILE" PUBLIC_BASE_URL)

# Django rejects Hosts outside ALLOWED_HOSTS, so probe with the public hostname.
probe_host="${PUBLIC_BASE_URL#*://}"
probe_host="${probe_host%%/*}"
probe_host="${probe_host:-localhost}"

wait_for_unit() {
  local unit="$1"
  local timeout="${2:-300}"
  local elapsed=0

  while ! systemctl is-active --quiet "$unit"; do
    if (( elapsed >= timeout )); then
      systemctl status "$unit" --no-pager
      echo "Timed out waiting for $unit" >&2
      exit 1
    fi
    sleep 2
    elapsed=$((elapsed + 2))
  done
}

# systemd reports the unit active as soon as the gunicorn arbiter is up, which
# is before the workers have loaded Django. Wait until the instance actually
# answers before taking the other one down.
wait_until_serving() {
  local port="$1"
  local timeout="${2:-300}"
  local elapsed=0

  until curl -fs -o /dev/null --max-time 5 \
      -H "Host: ${probe_host}" -H "X-Forwarded-Proto: https" \
      "http://127.0.0.1:${port}/readyz"; do
    if (( elapsed >= timeout )); then
      echo "Timed out waiting for 127.0.0.1:${port}/readyz" >&2
      exit 1
    fi
    sleep 2
    elapsed=$((elapsed + 2))
  done
}

restart_instance() {
  local i="$1"
  systemctl restart "astra-app@${i}.service"
  wait_for_unit "astra-app@${i}.service"
  wait_until_serving "800${i}"
}

restart_instance 1
# Give Caddy's passive health check (fail_duration 5s) time to forget
# instance 1's failures before instance 2 goes down.
sleep 10
restart_instance 2
