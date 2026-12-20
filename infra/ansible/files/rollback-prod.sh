#!/usr/bin/env bash
# Usage: rollback-prod.sh [--force]
# Redeploy the image recorded in last_app_image by the latest deploy. The database schema is NOT
# rolled back: if migrations were applied since that deploy, the old code runs on the newer
# schema, so the script lists them and refuses to continue without --force.
set -euo pipefail

# shellcheck source=astra-deploy-lib.sh
source "$(dirname "$0")/astra-deploy-lib.sh"

force=0
if [[ "${1:-}" == "--force" ]]; then
  force=1
elif [[ $# -gt 0 ]]; then
  echo "Usage: $(basename "$0") [--force]" >&2
  exit 1
fi

if [[ ! -s "$LAST_IMAGE_FILE" ]]; then
  echo "Missing or empty rollback image file $LAST_IMAGE_FILE" >&2
  exit 1
fi
rollback_image=$(cat "$LAST_IMAGE_FILE")

# --force skips the check entirely, so a rollback still works while the database is down.
if (( ! force )); then
  if [[ -f "$LAST_MIGRATIONS_FILE" ]]; then
    # Newer migrations are found with the running image, which knows about them. Captured on its
    # own: a failure inside `<( )` would go unnoticed and read as "no new migrations".
    current_migrations=$(applied_migrations "$(deployed_image)") || {
      echo "Could not list the applied migrations, so the schema check did not run; rerun with --force to skip it." >&2
      exit 1
    }
    newer_migrations=$(comm -13 "$LAST_MIGRATIONS_FILE" <(printf '%s\n' "$current_migrations"))
    warning="Migrations applied since $rollback_image was deployed (not rolled back):"$'\n'"$newer_migrations"
  else
    newer_migrations="unknown"
    warning="No migration snapshot ($LAST_MIGRATIONS_FILE), so schema changes since the last deploy can't be ruled out."
  fi

  if [[ -n "$newer_migrations" ]]; then
    echo "$warning" >&2
    echo "Restore the database first (Aurora point-in-time restore or a snapshot, see \"Rollback and the database\" in infra/README.md) or rerun with --force." >&2
    exit 1
  fi
fi

podman pull "$rollback_image"
set_deployed_image "$rollback_image"
"$(dirname "$0")/astra-rolling-restart.sh"
