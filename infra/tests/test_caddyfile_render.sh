#!/usr/bin/env bash
# Renders infra/systemd/Caddyfile.j2 for the production and staging variable sets and runs `caddy validate`
# on each with the Caddy image pinned in infra/systemd/caddy.env. Also checks that the origin-pull client
# certificate requirement lands on the app site only. Needs ansible and podman; binds no ports.
# Run from anywhere: infra/tests/test_caddyfile_render.sh
set -uo pipefail

script_dir=$(cd "$(dirname "$0")" && pwd)
template="$script_dir/../systemd/Caddyfile.j2"
# shellcheck disable=SC1091
source "$script_dir/../systemd/caddy.env"

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
# Stands in for /etc/astra/caddy-tls/origin-pull-ca.pem, which the play installs; a per-zone CA
# (caddy_origin_pull_ca_file) is validated the same way because only the path is in the Caddyfile.
cp "$script_dir/../systemd/cloudflare-origin-pull-ca.pem" "$work/origin-pull-ca.pem"
# Stands in for the Cloudflare Origin CA certificate and key the play installs next to it.
openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj "/CN=accounts.example.org" \
  -keyout "$work/origin-key.pem" -out "$work/origin-cert.pem" >/dev/null 2>&1 || { echo "FAIL: openssl"; exit 1; }

failed=0
fail() { echo "FAIL: $1"; failed=1; }

# render <name> <extra vars JSON>: writes $work/<name>.Caddyfile
render() {
  local name="$1" vars="$2"
  ansible localhost -c local -m ansible.builtin.template \
    -a "src=$template dest=$work/$name.Caddyfile" \
    -e '{"public_base_url_value": "https://accounts.example.org", "sentry_dsn_value": "", "caddy_origin_certificate_file_value": "", "caddy_redirect_hostnames_value": ["astra.example.org"]}' \
    -e "$vars" >"$work/$name.log" 2>&1 || { fail "$name: render"; tail -15 "$work/$name.log"; return 1; }
}

validate() {
  local name="$1" out
  if out=$(podman run --rm -v "$work/$name.Caddyfile:/etc/caddy/Caddyfile:ro,z" \
      -v "$work/origin-pull-ca.pem:/etc/caddy/tls/origin-pull-ca.pem:ro,z" \
      -v "$work/origin-cert.pem:/etc/caddy/tls/origin-cert.pem:ro,z" \
      -v "$work/origin-key.pem:/etc/caddy/tls/origin-key.pem:ro,z" \
      "$CADDY_IMAGE" caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile 2>&1); then
    echo "ok: $name validates"
  else
    fail "$name: caddy validate"
    echo "$out" | tail -15
  fi
}

# Names the site blocks that contain a line matching $2 in $work/$1.Caddyfile (the label of each block).
blocks_with() {
  awk -v pat="$2" '/^[^ \t#{}(][^{]*\{$/ {label=$0} /^}/ {label=""} $0 ~ pat && label != "" {print label}' "$work/$1.Caddyfile" | sort -u
}

proxies='"caddy_trusted_proxies_value": ["173.245.48.0/20", "2400:cb00::/32"]'
prod='"caddy_tls_internal_value": false, "caddy_cloudflare_only_value": true'

render production "{$proxies, $prod, \"caddy_origin_pull_required_value\": false}" && validate production
render production-aop "{$proxies, $prod, \"caddy_origin_pull_required_value\": true}" && validate production-aop
cert='"caddy_origin_certificate_file_value": "/src/cert.pem", "caddy_origin_certificate_key_file_value": "/src/key.pem"'
render production-cert "{$proxies, $prod, \"caddy_origin_pull_required_value\": true, $cert}" && validate production-cert
render staging '{"caddy_tls_internal_value": true, "caddy_trusted_proxies_value": [], "caddy_cloudflare_only_value": false, "caddy_origin_pull_required_value": false}' && validate staging

if [[ -f "$work/production-aop.Caddyfile" ]]; then
  got=$(blocks_with production-aop 'client_auth|import origin_pull_auth')
  if [[ "$got" == "accounts.example.org {" ]]; then
    echo "ok: the client certificate requirement is on the app site only"
  else
    fail "client certificate requirement is not on the app site only; found in: ${got:-no block}"
  fi
fi
if [[ -f "$work/production-cert.Caddyfile" ]]; then
  # With the Origin CA certificate every TLS site serves it (no ACME), and client_auth still stays on the app site.
  got=$(blocks_with production-cert '^    tls /etc/caddy/tls/origin-cert.pem /etc/caddy/tls/origin-key.pem')
  want=$'accounts.example.org {\nastra.example.org {'
  if [[ "$got" == "$(sort <<<"$want")" ]]; then
    echo "ok: the origin certificate is on the app site and the redirect hostnames"
  else
    fail "origin certificate placement; found in: ${got:-no block}"
  fi
  got=$(blocks_with production-cert 'client_auth|import origin_pull_auth')
  [[ "$got" == "accounts.example.org {" ]] || fail "client certificate requirement left the app site with an origin certificate; found in: ${got:-no block}"
fi
if grep -q "origin-cert.pem" "$work/production.Caddyfile" "$work/production-aop.Caddyfile" "$work/staging.Caddyfile" 2>/dev/null; then
  fail "the origin certificate must be used only when caddy_origin_certificate_file is set"
fi
if [[ -f "$work/production.Caddyfile" ]] && grep -q client_auth "$work/production.Caddyfile"; then
  fail "production without caddy_origin_pull_required must not ask for client certificates"
fi

# Prints "<path matchers or *> <response_header_timeout in seconds>" for every app upstream route.
upstream_timeouts() {
  podman run --rm -v "$work/$1.Caddyfile:/etc/caddy/Caddyfile:ro,z" "$CADDY_IMAGE" \
    caddy adapt --config /etc/caddy/Caddyfile --adapter caddyfile 2>/dev/null \
    | jq -r '.. | objects | select(.handle? != null)
        | select(any(.handle[]?; .handler == "reverse_proxy" and .upstreams[0].dial == "127.0.0.1:8001"))
        | "\((.match // [{}])[0].path // ["*"] | join(",")) \(.handle[0].transport.response_header_timeout / 1000000000)"'
}

if [[ -f "$work/production.Caddyfile" ]]; then
  timeouts=$(upstream_timeouts production)
  # A saturated instance must shed load fast on ordinary routes; long-running routes keep the long limit.
  got=$(awk '$1 == "*" {print $2}' <<<"$timeouts")
  [[ "$got" == "30" ]] || fail "the catch-all upstream route has response_header_timeout ${got:-none}s, want 30s"
  for route in /admin/\* /api/v1/email-tools/send-mail/attachments /api/v1/membership/invitations/upload \
      /api/v1/settings/avatar/upload /api/v1/elections/\*/tally /api/v1/elections/\*/conclude \
      /api/v1/membership/requests/bulk /api/v1/membership/invitations/bulk; do
    got=$(awk -v r="$route" '{n = split($1, p, ","); for (i = 1; i <= n; i++) if (p[i] == r) print $2}' <<<"$timeouts")
    [[ "$got" == "90" ]] || fail "route $route has response_header_timeout ${got:-none}s, want 90s"
  done
  echo "checked response_header_timeout per route"
fi

exit "$failed"
