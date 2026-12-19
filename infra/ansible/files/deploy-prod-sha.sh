#!/usr/bin/env bash
set -euo pipefail

# shellcheck source=astra-deploy-lib.sh
source "$(dirname "$0")/astra-deploy-lib.sh"

if [[ $# -ne 1 ]]; then
  echo "Usage: $(basename "$0") <sha256|sha256:hash|image@sha256:hash>" >&2
  exit 1
fi

digest_input="$1"
digest_input_normalized="$(printf '%s' "$digest_input" | tr '[:upper:]' '[:lower:]')"
digest_regex='^[0-9a-f]{64}$'
new_image=""

if [[ "$digest_input_normalized" == sha256:* ]]; then
  digest="$digest_input_normalized"
elif [[ "$digest_input_normalized" =~ $digest_regex ]]; then
  digest="sha256:$digest_input_normalized"
else
  new_image="$digest_input"
fi

if [[ -z "$new_image" ]]; then
  if [[ "$channel_image" == *@* ]]; then
    base_image="${channel_image%@*}"
  elif [[ "${channel_image##*/}" == *:* ]]; then
    base_image="${channel_image%:*}"
  else
    base_image="$channel_image"
  fi
  new_image="${base_image}@${digest}"
fi

exec "$(dirname "$0")/deploy-prod.sh" "$new_image"
