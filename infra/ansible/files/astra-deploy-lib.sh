# Shared by the deploy scripts; source it, don't run it.
#
# Two files decide which image the app units run:
#   astra.env      APP_IMAGE is the deploy channel (a tag such as ghcr.io/almalinux/astra:latest).
#                  Only a human or Ansible edits it, so "deploy latest" always means the channel.
#   app-image.env  APP_IMAGE is the digest that is deployed right now. astra-app@.service loads it
#                  after astra.env, so it wins. deploy, deploy-by-digest and rollback write only this.

ETC_DIR="${ASTRA_ETC_DIR:-/etc/astra}"
ENV_FILE="$ETC_DIR/astra.env"
IMAGE_ENV_FILE="$ETC_DIR/app-image.env"
# Image and per-app applied migrations from before the latest deploy, for rollback-prod.sh.
LAST_IMAGE_FILE="$ETC_DIR/last_app_image"
LAST_MIGRATIONS_FILE="$ETC_DIR/last_app_migrations"

# Migration lists are compared with comm, which needs one consistent sort order.
export LC_ALL=C

if [[ ! -f "$ENV_FILE" ]]; then
  echo "Missing $ENV_FILE" >&2
  exit 1
fi

# Read a key the way podman --env-file does (literal text after the first "=",
# last assignment wins) instead of sourcing the file, which would require valid shell.
env_value() {
  sed -n "s/^$2=//p" "$1" | tail -n 1
}

channel_image=$(env_value "$ENV_FILE" APP_IMAGE)
if [[ -z "$channel_image" ]]; then
  echo "APP_IMAGE is not set in $ENV_FILE" >&2
  exit 1
fi

# The image the app units run now: the deployed digest if there is one, else the channel.
deployed_image() {
  local image=""
  if [[ -f "$IMAGE_ENV_FILE" ]]; then
    image=$(env_value "$IMAGE_ENV_FILE" APP_IMAGE)
  fi
  echo "${image:-$channel_image}"
}

set_deployed_image() {
  local tmp_file
  tmp_file=$(mktemp "$IMAGE_ENV_FILE.XXXXXX")
  echo "APP_IMAGE=$1" > "$tmp_file"
  chmod 0644 "$tmp_file"
  mv "$tmp_file" "$IMAGE_ENV_FILE"
}

# Sorted "app.migration" names applied in the database, as seen by the given image.
# Run before migrating with the new image, and before rollback with the running one:
# either image lists every migration it knows, and [X] marks those applied in the DB.
# --skip-checks: this container lacks the app units' mounts, so file-based checks would warn falsely.
applied_migrations() {
  podman run --rm --env-file "$ENV_FILE" -e DJANGO_AUTO_MIGRATE=0 "$1" \
    python manage.py showmigrations --plan --skip-checks | sed -n 's/^\[X\] *//p' | sort
}
