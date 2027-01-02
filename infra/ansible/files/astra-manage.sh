#!/usr/bin/env bash
# Run `manage.py <command> [args...]` inside whichever Astra app container is running.
# Scheduled jobs use this so they keep working while one instance is restarting
# (deploys) or crash-looping, instead of being tied to astra-app-1.
set -euo pipefail

if [[ $# -lt 1 ]]; then
  echo "Usage: $(basename "$0") <manage.py command> [args...]" >&2
  exit 2
fi

container=$(podman ps --filter status=running --filter 'name=^astra-app-[12]$' --format '{{.Names}}' | sort | head -n 1)
if [[ -z "$container" ]]; then
  echo "No running astra-app container" >&2
  exit 1
fi

# Lifting a block belongs in the security log, and what a person runs here only reaches their terminal.
if [[ "$1" == clear_login_block ]]; then
  rc=0
  output=$(podman exec -i "$container" python astra_app/manage.py "$@" 2>&1) || rc=$?
  printf '%s\n' "$output"
  systemd-cat -t astra-clear_login_block <<<"$output" || echo "Could not write this to the journal" >&2
  exit "$rc"
fi

# The image's WORKDIR is /app/astra_app, so manage.py is at astra_app/manage.py.
# -i keeps stdin open for interactive commands such as maintenance_shell; timer units run with it closed.
exec podman exec -i "$container" python astra_app/manage.py "$@"
