# GaggiMate bookmark routing

Use **https://gaggi.robertboscacci.com/** on home Wi-Fi or Tailscale.
On December 2, 2026 the plain HTTP bookmark returned a Pi-hole 404 through
the OptiPlex tailnet address. The same hostname worked over HTTPS, and the
home LAN HTTP route already redirected. Opening the Pi-hole HTML page meant
the browser had resolved the hostname and reached a web server.

This directory owns port 80 on the OptiPlex tailnet IPv4 and IPv6 addresses.
Keep the bookmark in the named HTTPS redirect alongside the other private
services. The default virtual host serves Pi-hole. The LAN redirect and the
TLS routes belong to boscacci/rc under optiplex/front-door. When changing
either proxy, test both entrances. LAN Pi-hole should return 192.168.1.207
and Pi-hole on the tailnet should return 100.124.5.39 for the bookmark.

From OptiPlex, run the following read-only checks. Each HTTP request should
return 308 with the full path and query preserved. Each HTTPS request should
return 200 with a JSON content type. Run the same unpinned HTTPS bookmark
from the affected phone or laptop to check its own resolver and network.

```bash
host=gaggi.robertboscacci.com
for addr in 192.168.1.207 100.124.5.39; do
  dig +short @"$addr" "$host" A
  curl --noproxy '*' --max-time 5 --resolve "$host:80:$addr" \
    -sS -o /dev/null -w '%{http_code} %{redirect_url}\n' "http://$host/api/status?check=1"
  curl --noproxy '*' --max-time 8 --resolve "$host:443:$addr" \
    -sS -o /dev/null -w '%{http_code} %{content_type}\n' "https://$host/api/status"
done
```

If lookup fails, check the client's assigned resolver and the local records
in the rc front-door runbook. If only plain HTTP shows Pi-hole, inspect the
port-80 host rule on the failing interface. If the redirect works and the API
returns 502, check the controller at http://gaggimate.home.arpa/api/status.
The proxy bind-mounts nginx.conf as a single file. After replacing that file
in a release checkout, recreate the Compose service so it mounts the new
inode. For rollback, redeploy the previous approved configuration and repeat
the two-route checks.

Before applying a candidate, run `deploy/optiplex/vhf-dev-proxy/smoke-redirect.sh`
on OptiPlex. It starts the installed nginx image in an isolated network with
the candidate configuration and exercises HTTP on both tailnet address families.
