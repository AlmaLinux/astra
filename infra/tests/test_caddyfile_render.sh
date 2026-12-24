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
    -e '{"public_base_url_value": "https://accounts.example.org", "sentry_dsn_value": "", "caddy_origin_certificate_file_value": "", "caddy_redirect_hostnames_value": ["astra.example.org"], "caddy_client_ip_headers_value": []}' \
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
render production-sentry "{$proxies, $prod, \"caddy_origin_pull_required_value\": false, \"sentry_dsn_value\": \"https://key@o1.ingest.sentry.io/123\"}" && validate production-sentry
render staging '{"caddy_tls_internal_value": true, "caddy_trusted_proxies_value": [], "caddy_cloudflare_only_value": false, "caddy_origin_pull_required_value": false}' && validate staging

# Which headers name the client: behind Cloudflare only CF-Connecting-IP (X-Forwarded-For would let a
# Worker's request choose its address); trusted proxies without it keep both; a configured list wins.
# test_caddy_upload_stall.sh shows the effect on what the app receives.
render proxies-no-cf "{$proxies, \"caddy_tls_internal_value\": false, \"caddy_cloudflare_only_value\": false, \"caddy_origin_pull_required_value\": false}" && validate proxies-no-cf
render headers-explicit "{$proxies, $prod, \"caddy_origin_pull_required_value\": false, \"caddy_client_ip_headers_value\": [\"True-Client-IP\"]}" && validate headers-explicit
for want in "production:CF-Connecting-IP" "proxies-no-cf:CF-Connecting-IP X-Forwarded-For" "headers-explicit:True-Client-IP"; do
  name=${want%%:*}
  [[ -f "$work/$name.Caddyfile" ]] || continue
  got=$(sed -n 's/^ *client_ip_headers //p' "$work/$name.Caddyfile")
  [[ "$got" == "${want#*:}" ]] || fail "$name: client_ip_headers is '$got', want '${want#*:}'"
done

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

# One line per app upstream route, in the order Caddy tries them:
# "<paths>;<methods>;<excluded paths>;<response_header_timeout in s>;<request_buffers in bytes>"
# (an empty field means the matcher is absent).
upstream_routes() {
  podman run --rm -v "$work/$1.Caddyfile:/etc/caddy/Caddyfile:ro,z" "$CADDY_IMAGE" \
    caddy adapt --config /etc/caddy/Caddyfile --adapter caddyfile 2>/dev/null \
    | jq -r '.. | objects | select(.handle? != null)
        | select(any(.handle[]?; .handler == "reverse_proxy" and .upstreams[0].dial == "127.0.0.1:8001"))
        | (.match // [{}])[0] as $m
        | [($m.path // [] | join(",")), ($m.method // [] | join(",")), ($m.not // [] | map(.path // []) | add // [] | join(",")),
           (.handle[0].transport.response_header_timeout / 1000000000), .handle[0].request_buffers]
        | join(";")'
}

if [[ -f "$work/production.Caddyfile" ]]; then
  routes=$(upstream_routes production)
  route_line() { grep -n -m1 -- "$1" <<<"$routes" | cut -d: -f1; }
  field() { sed -n "${1}p" <<<"$routes" | cut -d';' -f"$2"; }

  # Routes with a body cap of their own must keep their long timeout and their buffer, and come
  # before the writes route, which would otherwise take them with a smaller buffer.
  writes=$(route_line ';POST,PUT,PATCH,DELETE;')
  [[ -n "$writes" ]] || fail "no route for write methods"
  for entry in "/api/v1/email-tools/send-mail/attachments;22000000" "/admin/*;10000000" \
      "/api/v1/settings/avatar/upload;6000000" "/api/v1/membership/invitations/upload;3000000"; do
    path=${entry%;*}; buffer=${entry#*;}
    n=$(route_line "$path")
    if [[ -z "$n" || -z "$writes" || "$n" -ge "$writes" ]]; then fail "$path is not routed before the writes route"; continue; fi
    [[ "$(field "$n" 4)" == "90" && "$(field "$n" 5)" == "$buffer" ]] \
      || fail "$path has timeout $(field "$n" 4)s and buffer $(field "$n" 5), want 90s and $buffer"
  done

  if [[ -n "$writes" ]]; then
    [[ "$(field "$writes" 4)" == "90" && "$(field "$writes" 5)" == "1000000" ]] \
      || fail "the writes route has timeout $(field "$writes" 4)s and buffer $(field "$writes" 5), want 90s and 1000000"
    # The anonymous sign-in flows stay on the short timeout: they are the public attack surface.
    excluded=$(field "$writes" 3)
    for path in /login/ '/api/v1/auth/*'; do
      [[ ",$excluded," == *",$path,"* ]] || fail "$path is not excluded from the writes route"
    done
  fi

  # Everything else, reads included, is the last route and fails fast, so a saturated instance sheds load.
  last=$(wc -l <<<"$routes")
  [[ "$(field "$last" 1)$(field "$last" 2)" == "" && "$(field "$last" 4)" == "30" ]] \
    || fail "the last upstream route is not the 30s catch-all: $(sed -n "${last}p" <<<"$routes")"
  [[ -z "$writes" || "$writes" -lt "$last" ]] || fail "the writes route comes after the catch-all"
  echo "checked upstream route timeouts and order"

  # Only the routes without a file body skip a failed instance (they cover restarts); a refused upload
  # must not mark an instance down (test_caddy_upload_stall.sh runs the behaviour). The writes route and
  # the catch-all are the last two routes.
  passive=$(podman run --rm -v "$work/production.Caddyfile:/etc/caddy/Caddyfile:ro,z" "$CADDY_IMAGE" \
    caddy adapt --config /etc/caddy/Caddyfile --adapter caddyfile 2>/dev/null \
    | jq -r '[.. | objects | select(.handler? == "reverse_proxy" and .upstreams[0].dial == "127.0.0.1:8001")
        | (.health_checks.passive.fail_duration // 0) / 1000000000] | join(",")')
  [[ "$passive" == "0,0,0,0,5,5" ]] || fail "passive fail_duration per upstream route is '$passive', want 0,0,0,0,5,5 (uploads, writes, catch-all)"

  # Every route stamps the time it sends a request on, replacing whatever the client sent: the app drops
  # requests that then waited too long (core.middleware.StaleRequestMiddleware).
  stamps=$(podman run --rm -v "$work/production.Caddyfile:/etc/caddy/Caddyfile:ro,z" "$CADDY_IMAGE" \
    caddy adapt --config /etc/caddy/Caddyfile --adapter caddyfile 2>/dev/null \
    | jq -r '[.. | objects | select(.handler? == "reverse_proxy" and .upstreams[0].dial == "127.0.0.1:8001")
        | .headers.request.set["X-Request-Start"] // ["none"] | .[0]] | join(",")')
  want=$(printf '{http.time.now.unix_ms},%.0s' 1 2 3 4 5 6)
  [[ "$stamps," == "$want" || "$stamps," == "${want//http./}" ]] \
    || fail "X-Request-Start per upstream route is '$stamps', want {time.now.unix_ms} on all six"
fi

# HetrixTools' page checks stay out of Caddy's log, the same requests config.logging_filters.HetrixAccessFilter
# keeps out of the app's. One line per log_skip route: "<methods>;<paths>;<User-Agent>".
if [[ -f "$work/production.Caddyfile" ]]; then
  hetrix_ua=$(sed -n 's/^_HETRIX_USER_AGENT = "\(.*\)"$/\1/p' "$script_dir/../../astra_app/config/logging_filters.py")
  skips=$(podman run --rm -v "$work/production.Caddyfile:/etc/caddy/Caddyfile:ro,z" "$CADDY_IMAGE" \
    caddy adapt --config /etc/caddy/Caddyfile --adapter caddyfile 2>/dev/null \
    | jq -r '.. | objects | select(.handle? != null) | select(any(.handle[]?; .handler == "vars" and .log_skip == true))
        | (.match // [{}])[0] as $m
        | [($m.method // [] | join(",")), ($m.path // [] | join(",")), ($m.header["User-Agent"] // [] | join(","))]
        | join(";")')
  if [[ -n "$hetrix_ua" ]] && grep -qxF "GET,HEAD;/,/login,/login/;$hetrix_ua" <<<"$skips"; then
    echo "ok: HetrixTools page checks are skipped in the access log"
  else
    fail "no log_skip route for HetrixTools page checks; log_skip routes: ${skips:-none}"
  fi
fi

# The site-wide 1 MB cap runs before the Sentry tunnel's handle, so the tunnel (session replays are
# larger) must be excluded from it for its own 5 MB cap to apply.
if [[ -f "$work/production-sentry.Caddyfile" ]]; then
  caps=$(podman run --rm -v "$work/production-sentry.Caddyfile:/etc/caddy/Caddyfile:ro,z" "$CADDY_IMAGE" \
    caddy adapt --config /etc/caddy/Caddyfile --adapter caddyfile 2>/dev/null \
    | jq -r '.. | objects | select(.handle? != null) | select(any(.handle[]?; .handler == "request_body"))
        | [(.handle[] | select(.handler == "request_body") | .max_size),
           ((.match // [{}])[0] | (.path // [] | join(",")) + "|" + (.not // [] | map(.path // []) | add // [] | join(",")))]
        | join(";")')
  default_cap=$(grep -m1 '^1000000;' <<<"$caps")
  [[ -n "$default_cap" ]] || fail "no 1 MB default body cap found"
  [[ "$default_cap" == *"/_ci/envelope/"* ]] || fail "the 1 MB default cap still applies to /_ci/envelope/: $default_cap"
  grep -q '^5000000;' <<<"$caps" || fail "the tunnel has no 5 MB cap of its own"
  echo "checked the Sentry tunnel body cap"
fi

exit "$failed"
