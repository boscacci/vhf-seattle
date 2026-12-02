#!/usr/bin/env bash
# Exercise this config with the installed proxy image in a private network namespace.
set -euo pipefail
cd "$(dirname "$0")"
proxy=vhf-dev-tailnet-proxy
image=$(docker inspect --format '{{.Image}}' "$proxy")
docker run --rm --network none --cap-add NET_ADMIN \
  --sysctl net.ipv6.conf.all.disable_ipv6=0 \
  --volumes-from "$proxy:ro" -v "$PWD/nginx.conf:/etc/nginx/nginx.conf:ro" \
  "$image" sh -eu -c '
    ip addr add 100.124.5.39/32 dev lo
    ip -6 addr add fd7a:115c:a1e0::2601:597/128 dev lo
    nginx -t
    nginx
    host=gaggi.robertboscacci.com
    for addr in 100.124.5.39 "[fd7a:115c:a1e0::2601:597]"; do
      result=$(curl --noproxy "*" --max-time 5 --resolve "$host:80:$addr" \
        -sS -o /dev/null -w "%{http_code} %{redirect_url}" "http://$host/api/status?check=1")
      echo "$addr $result"
      test "$result" = "308 https://$host/api/status?check=1"
    done
  '
