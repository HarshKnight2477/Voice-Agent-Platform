/** Where test calls connect to. LiveKit Cloud also sends browsers to its servers per region. */
function liveKitSources(url: string | undefined): string[] {
  if (!url || !URL.canParse(url)) return [];
  const { host, hostname } = new URL(url);
  const at = hostname.endsWith(".livekit.cloud") ? "*.livekit.cloud" : host;
  return [`https://${at}`, `wss://${at}`];
}

/**
 * What a page may load and where it may connect. Only scripts with this request's nonce run, so
 * text that somehow ended up in a page as HTML can't act as the signed-in person or send data
 * elsewhere. Development needs eval and the dev server's own connection.
 */
export function contentSecurityPolicy(nonce: string, liveKitUrl: string | undefined, dev: boolean): string {
  const scripts = `'self' 'nonce-${nonce}' 'strict-dynamic'${dev ? " 'unsafe-eval'" : ""}`;
  const connect = ["'self'", ...(dev ? ["ws:", "http:"] : liveKitSources(liveKitUrl))].join(" ");
  return [
    "default-src 'self'",
    `script-src ${scripts}`,
    "style-src 'self' 'unsafe-inline'",
    "img-src 'self' data: blob:",
    "font-src 'self'",
    "media-src 'self' data: blob:",
    "worker-src 'self' blob:",
    `connect-src ${connect}`,
    "object-src 'none'",
    "base-uri 'none'",
    "form-action 'self'",
    "frame-ancestors 'none'",
  ].join("; ");
}
