#!/usr/bin/env bash
set -euo pipefail

# The Docker image layout is /app/astra_app/<repo>, so manage.py lives under
# /app/astra_app/astra_app/manage.py.
if [[ -f "/app/astra_app/astra_app/manage.py" ]]; then
  cd /app/astra_app/astra_app/
elif [[ -f "/app/astra_app/manage.py" ]]; then
  cd /app/astra_app/
else
  echo "[entrypoint] Could not find manage.py under /app/astra_app" >&2
  exit 1
fi

retries="${DJANGO_MIGRATE_RETRIES:-10}"

# Retry a manage.py command until it succeeds. Success is returned explicitly: after a
# `break` the loop counter is the successful attempt, which can't be told apart from
# "failed on the last attempt".
run_with_retry() {
  local attempt
  for attempt in $(seq 1 "$retries"); do
    if python manage.py "$@"; then
      return 0
    fi
    echo "[entrypoint] $1 failed; retry ${attempt}/${retries} in 2s"
    sleep 2
  done
  echo "[entrypoint] $1 failed after ${retries} attempts" >&2
  return 1
}

echo "[entrypoint] Running migrations (with retry)..."
run_with_retry createcachetable
run_with_retry migrate --noinput --skip-checks
