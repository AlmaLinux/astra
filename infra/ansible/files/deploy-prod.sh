#!/usr/bin/env bash
# Usage: deploy-prod.sh [image]
# Pull the channel image (APP_IMAGE in astra.env), or the given image, migrate, then restart the
# app instances one at a time. The deployed digest goes to app-image.env, never to astra.env.
set -euo pipefail

# shellcheck source=astra-deploy-lib.sh
source "$(dirname "$0")/astra-deploy-lib.sh"

target="${1:-$channel_image}"

current_digest=""
current_image_id=""
for container_name in astra-app-1 astra-app-2; do
  if podman inspect "$container_name" >/dev/null 2>&1; then
    current_image_id=$(podman inspect "$container_name" --format '{{.Image}}')
    if [[ -n "$current_image_id" ]]; then
      break
    fi
  fi
done

repo_digest_format='{{if .RepoDigests}}{{index .RepoDigests 0}}{{end}}'
if [[ -n "$current_image_id" ]]; then
  current_digest=$(podman image inspect "$current_image_id" --format "$repo_digest_format")
elif podman image inspect "$(deployed_image)" >/dev/null 2>&1; then
  current_digest=$(podman image inspect "$(deployed_image)" --format "$repo_digest_format")
fi

podman pull "$target"
new_digest=$(podman image inspect "$target" --format "$repo_digest_format")
if [[ -z "$new_digest" ]]; then
  echo "Could not resolve $target to a digest" >&2
  exit 1
fi

# Re-running a deploy (a retry, or the same image again) must not overwrite the rollback
# target with the image that is already running.
if [[ "$new_digest" == "$current_digest" ]]; then
  echo "$new_digest is already running; keeping the rollback marker."
elif [[ -n "$current_digest" ]]; then
  # Snapshot the schema before migrating so rollback-prod.sh can warn about newer migrations.
  migrations=$(applied_migrations "$new_digest")
  echo "$current_digest" > "$LAST_IMAGE_FILE"
  echo "$migrations" > "$LAST_MIGRATIONS_FILE"
fi

migration_container="astra-migrate-$(date +%s)"
if ! podman run --rm --name "$migration_container" --env-file "$ENV_FILE" "$new_digest" migrate.sh; then
  echo "Migration failed; containers were not restarted." >&2
  exit 1
fi

set_deployed_image "$new_digest"
"$(dirname "$0")/astra-rolling-restart.sh"

# CADDY_IMAGE is pinned by digest, so a bump committed to caddy.env only takes effect once pulled
# and restarted. Caddy is restarted only when the pulled image differs from the running one.
if [[ -f "$ETC_DIR/caddy.env" ]]; then
  caddy_image=$(env_value "$ETC_DIR/caddy.env" CADDY_IMAGE)
  podman pull "$caddy_image"
  if [[ "$(podman image inspect "$caddy_image" --format '{{.Id}}')" != "$(podman inspect astra-caddy --format '{{.Image}}' 2>/dev/null || true)" ]]; then
    systemctl restart astra-caddy.service
  fi
fi
