#!/usr/bin/env bash
# Two refused uploads (the app answers without reading the body and closes) must not make the next
# request wait. Renders infra/systemd/Caddyfile.j2, runs it in the Caddy image pinned in
# infra/systemd/caddy.env in front of two upstreams that behave like gunicorn answering a refused upload,
# and times a GET after two concurrent anonymous 10 MB uploads. It also checks, with the test client as a
# trusted proxy (as Cloudflare is in production), which client address the upstream is told when a request
# carries a Cloudflare CF-Connecting-IP and a forged X-Forwarded-For, and that X-Request-Start is Caddy's
# own, stamped after a slow upload has arrived. Needs ansible and podman, plus the
# astra-web image for its python; binds no host ports (everything shares one pod).
# Run from anywhere: infra/tests/test_caddy_upload_stall.sh
set -uo pipefail

script_dir=$(cd "$(dirname "$0")" && pwd)
# shellcheck disable=SC1091
source "$script_dir/../systemd/caddy.env"
python_image=${PYTHON_IMAGE:-docker.io/library/astra-web:latest}

work=$(mktemp -d)
pod="astra-upload-stall-$$"
cleanup() { podman pod rm -f "$pod" >/dev/null 2>&1; rm -rf "$work"; }
trap cleanup EXIT

ansible localhost -c local -m ansible.builtin.template \
  -a "src=$script_dir/../systemd/Caddyfile.j2 dest=$work/Caddyfile" \
  -e '{"public_base_url_value": "https://localhost", "sentry_dsn_value": "", "caddy_origin_certificate_file_value": "", "caddy_redirect_hostnames_value": [], "caddy_tls_internal_value": true, "caddy_trusted_proxies_value": ["127.0.0.0/8", "::1", "173.245.48.0/20"], "caddy_client_ip_headers_value": [], "caddy_cloudflare_only_value": true, "caddy_origin_pull_required_value": false}' \
  >"$work/render.log" 2>&1 || { echo "FAIL: render"; tail -15 "$work/render.log"; exit 1; }

podman pod create --name "$pod" >/dev/null || { echo "FAIL: pod create"; exit 1; }
for port in 8001 8002; do
  podman run -d --pod "$pod" --entrypoint python -v "$script_dir/caddy_upload_stall.py:/probe.py:ro,z" \
    "$python_image" /probe.py upstream "$port" >/dev/null 2>&1 &
done
wait
mkdir "$work/run"
# The Caddyfile puts the admin socket in /run/caddy, which the unit provides on the host.
podman run -d --pod "$pod" --name "$pod-caddy" -v "$work/Caddyfile:/etc/caddy/Caddyfile:ro,z" \
  -v "$work/run:/run/caddy:z" "$CADDY_IMAGE" \
  caddy run --config /etc/caddy/Caddyfile --adapter caddyfile >/dev/null || { echo "FAIL: caddy start"; exit 1; }

for _ in $(seq 40); do
  if podman run --rm --pod "$pod" --entrypoint python "$python_image" -c \
      'import socket; socket.create_connection(("127.0.0.1", 443), 1)' >/dev/null 2>&1; then break; fi
  sleep 0.5
done

out=$(podman run --rm --pod "$pod" --entrypoint python -v "$script_dir/caddy_upload_stall.py:/probe.py:ro,z" \
  "$python_image" -c 'import sys; sys.path.insert(0, "/"); import probe; sys.exit(probe.probe())' 2>&1)
status=$?
echo "$out"
if [[ $status -eq 0 ]]; then
  echo "ok: refused uploads do not stall the next request"
else
  podman logs "$pod-caddy" 2>&1 | grep -E '"level":"(error|warn)"' | tail -5
fi
exit "$status"
