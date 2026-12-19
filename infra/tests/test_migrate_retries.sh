#!/usr/bin/env bash
# docker/migrate.sh must exit 0 whenever an attempt succeeds, including the last one.
# Needs the image layout (/app/astra_app/manage.py), so run it inside the app image:
#   podman run --rm -v "$PWD:/app:z" --entrypoint bash <image> /app/infra/tests/test_migrate_retries.sh
set -uo pipefail

script_dir=$(cd "$(dirname "$0")" && pwd)
migrate_sh="$script_dir/../../docker/migrate.sh"

stub_dir=$(mktemp -d)
trap 'rm -rf "$stub_dir"' EXIT

# `python manage.py <cmd>` fails for the first $FAILURES calls of each command, then succeeds.
cat > "$stub_dir/python" <<'EOF'
#!/usr/bin/env bash
counter="$STUB_DIR/count-$2"
n=$(( $(cat "$counter" 2>/dev/null || echo 0) + 1 ))
echo "$n" > "$counter"
(( n > FAILURES ))
EOF
cat > "$stub_dir/sleep" <<'EOF'
#!/usr/bin/env bash
EOF
chmod +x "$stub_dir/python" "$stub_dir/sleep"

failed=0
check() {
  local name="$1" retries="$2" failures="$3" want_rc="$4" got_rc
  rm -f "$stub_dir"/count-*
  PATH="$stub_dir:$PATH" STUB_DIR="$stub_dir" FAILURES="$failures" DJANGO_MIGRATE_RETRIES="$retries" \
    bash "$migrate_sh" >/dev/null 2>&1
  got_rc=$?
  if (( got_rc != want_rc )); then
    echo "FAIL: $name (exit $got_rc, wanted $want_rc)"
    failed=1
  else
    echo "ok: $name"
  fi
}

check "succeeds first try with one retry allowed" 1 0 0
check "succeeds on the last of three attempts" 3 2 0
check "fails when every attempt fails" 3 3 1

exit "$failed"
