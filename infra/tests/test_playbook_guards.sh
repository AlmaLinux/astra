#!/usr/bin/env bash
# The playbook must refuse unsafe defaults instead of silently applying them. Runs only the guarded
# tasks (by tag) against localhost, without privileges and in check mode, so nothing on this machine changes.
# Needs ansible-playbook. Run from anywhere: infra/tests/test_playbook_guards.sh
set -uo pipefail

script_dir=$(cd "$(dirname "$0")" && pwd)
playbook="$script_dir/../ansible/astra_ec2.yml"

failed=0
# Runs the tasks tagged $1 with the extra vars $2 (JSON); echoes the output, returns ansible's exit code.
run_tag() {
  ansible-playbook "$playbook" -i localhost, -c local --check --tags "$1" -e ansible_become=false -e "$2" 2>&1
}

check() {
  local name="$1" want_rc="$2" want_text="$3" tag="$4" vars="$5" out rc
  out=$(run_tag "$tag" "$vars")
  rc=$?
  if (( want_rc == 0 && rc != 0 )) || (( want_rc != 0 && rc == 0 )); then
    echo "FAIL: $name (exit $rc, wanted $([[ $want_rc == 0 ]] && echo 0 || echo non-zero))"
    echo "$out" | tail -15
    failed=1
  elif [[ -n "$want_text" ]] && ! grep -q "$want_text" <<<"$out"; then
    echo "FAIL: $name (output lacks: $want_text)"
    echo "$out" | tail -15
    failed=1
  else
    echo "ok: $name"
  fi
}

proxies='"caddy_trusted_proxies": ["173.245.48.0/20"]'
check "refuses an empty caddy_trusted_proxies" 1 "caddy_trusted_proxies" validate '{}'
check "accepts trusted proxies" 0 "" validate "{$proxies}"
check "accepts staging with its own certificate and no proxies" 0 "" validate '{"caddy_tls_internal": true}'

check "refuses caddy_cloudflare_only without trusted proxies" 1 "caddy_cloudflare_only" validate \
  '{"caddy_tls_internal": true, "caddy_cloudflare_only": true}'
check "accepts caddy_cloudflare_only with trusted proxies" 0 "" validate "{$proxies, \"caddy_cloudflare_only\": true}"

check "refuses an origin certificate without its key" 1 "together" validate \
  "{$proxies, \"caddy_origin_certificate_file\": \"/tmp/cert.pem\"}"
check "refuses an origin certificate on staging" 1 "together" validate \
  '{"caddy_tls_internal": true, "caddy_origin_certificate_file": "/tmp/c.pem", "caddy_origin_certificate_key_file": "/tmp/k.pem"}'
check "accepts an origin certificate with its key" 0 "" validate \
  "{$proxies, \"caddy_origin_certificate_file\": \"/tmp/c.pem\", \"caddy_origin_certificate_key_file\": \"/tmp/k.pem\"}"

# An undefined freeipa_verify_ssl must leave FREEIPA_VERIFY_SSL alone (the task is skipped).
check "skips FREEIPA_VERIFY_SSL when freeipa_verify_ssl is undefined" 0 "skipping" freeipa_verify_ssl \
  '{"freeipa_host": "ipa.example.org"}'

exit "$failed"
