import { isIPv4 } from "node:net";

export function rumBrowserArgs(ip = process.env.TALKINGBOATS_RUM_SMOKE_ENDPOINT_IP) {
  if (!ip) return [];
  if (!isIPv4(ip)) throw new Error("RUM smoke endpoint must be a single IPv4 address");
  return [`--host-resolver-rules=MAP dataplane.rum.us-west-2.amazonaws.com ${ip}`];
}
