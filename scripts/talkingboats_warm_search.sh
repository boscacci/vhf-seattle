#!/usr/bin/env bash
set -euo pipefail

script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
search_warm_url="${TALKINGBOATS_SEARCH_WARM_URL:-}"
search_warm_timeout_seconds="${TALKINGBOATS_SEARCH_WARM_TIMEOUT_SECONDS:-40}"
if [[ $# -gt 1 || ( $# -eq 1 && $1 != --required ) ]]; then exit 2; fi

if [[ -z "${search_warm_url}" ]]; then
  lan_address="$(/bin/bash "${script_dir}/talkingboats_lan_address.sh")"
  search_warm_url="http://${lan_address}:8034/api/clips/search?q=seattle+traffic&limit=1&recency=24h"
fi

# ExecStartPost runs before Uvicorn is listening. Only readiness is essential.
# A timed-out query keeps working in its thread. Never queue another behind it.
if [[ ${1:-} != --required ]]; then
  if ! timeout 20s curl --fail --silent --show-error --max-time 2 \
    --retry 15 --retry-delay 1 --retry-connrefused \
    "${search_warm_url%%/api/*}/healthz" >/dev/null; then
    echo 'event=talkingboats_api_readiness status=unavailable' >&2
    exit 1
  fi
  # Stay within systemd's start deadline even with a custom curl timeout.
  if ! [[ "$search_warm_timeout_seconds" =~ ^([1-9]|[1-3][0-9]|40)$ ]]; then
    search_warm_timeout_seconds=40
  fi
fi

if curl --fail --silent --show-error --max-time "${search_warm_timeout_seconds}" \
  "${search_warm_url}" >/dev/null; then
  echo "event=talkingboats_search_warm status=ok elapsed_s=$SECONDS"
elif [[ ${1:-} == --required ]]; then
  echo "event=talkingboats_search_warm status=failed elapsed_s=$SECONDS" >&2
  exit 1
else
  echo "event=talkingboats_search_warm status=degraded elapsed_s=$SECONDS" >&2
fi
