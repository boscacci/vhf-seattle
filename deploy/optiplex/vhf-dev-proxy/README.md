# GaggiMate bookmark routing

Use the HTTPS bookmark on home Wi-Fi or with Tailscale connected. The old HTTP bookmark
should redirect to HTTPS while keeping the path and query string.
[Open GaggiMate](https://gaggi.robertboscacci.com/)

## December 2, 2026 incident

The reported symptom was a Pi-hole error when opening GaggiMate. On OptiPlex, the
bookmark resolved to the expected address through each Pi-hole entrance. The LAN
returned an HTTP 308 redirect and HTTPS worked through both routes. Plain HTTP through
the tailnet instead returned Pi-hole’s 404 page. The tailnet Nginx listener lacked the
GaggiMate hostname, so its default virtual host forwarded the request to Pi-hole.

[PR #58](https://github.com/boscacci/vhf-seattle/pull/58) added the hostname to the
HTTPS redirect on the tailnet IPv4 and IPv6 listeners and added a regression test. The
live deployment of
[`vhf-dev-proxy/v0.1.1`](https://github.com/boscacci/vhf-seattle/tree/vhf-dev-proxy/v0.1.1)
passed the redirect check on LAN IPv4, tailnet IPv4, and tailnet IPv6. Pi-hole returned
the expected A records, the bookmark API and profile WebSocket passed, and the Pi-hole
admin URL returned its normal login redirect. These were server-side checks. The
affected client's network and original URL were unverified.

## Which service owns each route

| Entrance | Expected result | Owner |
| --- | --- | --- |
| Bookmark A query to LAN Pi-hole | `192.168.1.207` | Pi-hole local records |
| Bookmark A query to tailnet Pi-hole or public DNS | `100.124.5.39` | Pi-hole local records or Route 53 |
| LAN TCP 80 | `308` to HTTPS | Shared OptiPlex front door |
| Tailnet TCP 80 on IPv4 and IPv6 | `308` to HTTPS | `vhf-dev-tailnet-proxy`, configured by [nginx.conf](nginx.conf) |
| Bookmark HTTPS | Shared TLS front door routes by hostname to GaggiMate Caddy | Shared OptiPlex front door |
| `gaggimate.home.arpa` | Direct controller address for LAN diagnostics | Pi-hole local records |

The public A record publishes a private Tailscale address. Home clients that use a
public resolver or browser Secure DNS can receive the tailnet answer and need Tailscale
to reach it. Pi-hole's LAN answer is used by home clients on the DHCP-provided resolver.
Keep the bookmark private through the home LAN and Tailscale.

## Diagnose a recurrence

Start with the exact URL, network, Tailscale state, and browser error on the affected
device. Compare its usual resolver with the expected Pi-hole answer. From a terminal on
the client, use `dig +short gaggi.robertboscacci.com A` and open the normal bookmark
without forcing an address. The browser's Secure DNS configuration can make its resolver
differ from the terminal's.

| Symptom | Check |
| --- | --- |
| DNS returns NXDOMAIN, times out, or gives an address from the other route | Check the client's assigned resolver and Secure DNS setting. Compare a direct query to the Pi-hole address reachable from that client. Use the shared front-door DNS runbook for record repair. |
| Plain HTTP shows a Pi-hole page | Check for a 308 on the failing interface. The response means the browser reached a web server. On the tailnet, inspect the named redirect in this repository's running proxy. |
| HTTPS shows Pi-hole or a certificate warning | Check the certificate and SNI route on the shared front door. Keep certificate verification enabled. |
| HTTPS `/proxy-healthz` passes and `/api/status` returns 502 | Check the controller directly on the LAN at `http://gaggimate.home.arpa/api/status`. If it is unreachable, check the display and its Wi-Fi association. |
| All OptiPlex probes pass and the client's bookmark still fails | Check whether the client can route to the address it resolved. Test on home Wi-Fi and on Tailscale separately when available. |

## Verify from OptiPlex

Run the following read-only checks on OptiPlex with `dig`, `curl`, `jq`, and Tailscale
available. The pinned requests test routing independently of DNS while retaining the
hostname for HTTP and TLS.

```bash
set -eu
bookmark=gaggi.robertboscacci.com
lan_ip=192.168.1.207
tailnet_ip=$(tailscale ip -4)
tailnet_ipv6=$(tailscale ip -6)
expected_redirect="308 https://$bookmark/api/status?check=1"

for resolver in "$lan_ip" "$tailnet_ip"; do
  answer=$(dig +time=2 +tries=1 +short @"$resolver" "$bookmark" A)
  printf 'DNS %s -> %s\n' "$resolver" "$answer"
  test "$answer" = "$resolver"
done

for address in "$lan_ip" "$tailnet_ip" "[$tailnet_ipv6]"; do
  redirect=$(curl --noproxy '*' --max-time 6 --resolve "$bookmark:80:$address" \
    -fsS -o /dev/null -w '%{http_code} %{redirect_url}' "http://$bookmark/api/status?check=1")
  printf 'HTTP %s -> %s\n' "$address" "$redirect"
  test "$redirect" = "$expected_redirect"
done

for address in "$lan_ip" "$tailnet_ip"; do
  proxy_health=$(curl --noproxy '*' --max-time 6 --resolve "$bookmark:443:$address" \
    -fsS "https://$bookmark/proxy-healthz")
  test "$proxy_health" = gaggimate-tls-ok
  status=$(curl --noproxy '*' --max-time 8 --resolve "$bookmark:443:$address" \
    -fsS "https://$bookmark/api/status")
  jq -e '(.ct | type) == "number" and (.mode | type) == "number"' >/dev/null <<<"$status"
  printf 'HTTPS %s -> proxy and controller healthy\n' "$address"
done
```

Run `npm run health` in the GaggiMate configuration repository to verify the controller
API and profile WebSocket through the bookmark and both diagnostic URLs. A client smoke
test opens the HTTPS bookmark on the phone or laptop that saw the failure and confirms
the dashboard loads.

If the tailnet HTTP rule appears stale, inspect the running proxy with `docker exec
vhf-dev-tailnet-proxy nginx -T`. In the same server block, look for the IPv4 and IPv6
port-80 listeners, the `gaggi.robertboscacci.com` hostname, and the 308 return. Compare
the mounted config SHA-256 below against the checkout before recreating the service.

## Validate, deploy, and recover

1. On OptiPlex, run [smoke-redirect.sh](smoke-redirect.sh) from the reviewed checkout.
   It starts the installed Nginx image in a disposable network namespace and asserts the
   exact 308 redirect on both tailnet address families. Run `pytest -q
   tests/test_pihole_tailnet_routing.py` from the repository root for the configuration
   regression check.
2. Select the dev-tested config with an immutable tag. Record the tag, commit, config
   SHA-256, running image ID, and live target with the human approval before activation.
   Development tests run in the isolated proxy, which leaves the shared listeners
   available.
3. Use the inspection commands below to find the live mount and record its current
   config hash. Confirm the local image tag resolves to the tested image ID.
   Fast-forward the clean checkout used by the proxy to the approved release commit. Run
   the following commands from `deploy/optiplex/vhf-dev-proxy` in that checkout. Nginx
   bind-mounts a single file, so recreating the service picks up the new inode after Git
   replaces the file. The service reuses the installed image and Compose leaves the
   other services running.
4. Compare the disk and mounted SHA-256 values against the approved config. Repeat the
   verification. The Pi-hole admin fallback should return 302 to
   `http://pi.hole/admin/login`. If a release fails, keep the DNS records and use the
   approved rollback procedure to redeploy a prior known-good configuration through the
   same Compose service. Verify the route and Pi-hole again. The HTTPS bookmark remains
   the direct entry point when the failure affects only HTTP redirects.

```sh
docker inspect vhf-dev-tailnet-proxy --format '{{range .Mounts}}{{if eq .Destination "/etc/nginx/nginx.conf"}}{{.Source}}{{end}}{{end}}'
docker exec vhf-dev-tailnet-proxy sha256sum /etc/nginx/nginx.conf
docker image inspect nginx:1.27-alpine --format '{{.Id}}'
docker inspect vhf-dev-tailnet-proxy --format '{{.Image}}'
```

```sh
docker compose up -d --no-build --pull never --force-recreate vhf-dev-proxy
docker exec vhf-dev-tailnet-proxy nginx -t
sha256sum nginx.conf
docker exec vhf-dev-tailnet-proxy sha256sum /etc/nginx/nginx.conf
curl --noproxy '*' --max-time 5 --resolve "pi.hole:80:$(tailscale ip -4)" \
  -sS -o /dev/null -w '%{http_code} %{redirect_url}\n' http://pi.hole/admin/
```
