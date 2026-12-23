export const SERVER_OFF = "server_off";

// About one connection only, or set again by fetch.
const NOT_PASSED_ON = ["connection", "content-length", "host", "keep-alive", "transfer-encoding", "upgrade", "expect"];

function problem(status: number, code: string, title: string): Response {
  return Response.json(
    { type: `https://errors.voice-platform.dev/${code}`, title, status, code },
    { status, headers: { "content-type": "application/problem+json", "cache-control": "no-store" } },
  );
}

const off = () => problem(503, SERVER_OFF, "The server is switched off at the moment. Please try again later.");

/** Sends a request to the API on another computer, with the secret that says it is this website. */
export async function forward(request: Request, to: { origin?: string; secret?: string }): Promise<Response> {
  if (!to.origin || !to.secret) return off();
  const url = new URL(request.url);
  const headers = new Headers(request.headers);
  for (const name of NOT_PASSED_ON) headers.delete(name);
  // Vercel sets x-real-ip itself; whatever the visitor sent under our own names is replaced.
  headers.set("x-web-client-ip", request.headers.get("x-real-ip") ?? "");
  headers.set("x-web-proxy-secret", to.secret);
  const hasBody = !["GET", "HEAD"].includes(request.method);
  let answer: Response;
  try {
    answer = await fetch(`${to.origin}${url.pathname}${url.search}`, {
      method: request.method,
      headers,
      body: hasBody ? await request.arrayBuffer() : undefined,
      redirect: "manual",
      cache: "no-store",
      signal: AbortSignal.timeout(55_000),
    });
  } catch {
    return off();
  }
  // The API names each answer, except when it fails itself (500). Any other answer without a
  // name comes from the tunnel, because the API isn't there.
  if (!answer.headers.has("x-request-id") && answer.status !== 500) return off();
  const back = new Headers(answer.headers);
  for (const name of ["content-encoding", "content-length", "transfer-encoding", "connection"]) back.delete(name);
  return new Response(answer.body, { status: answer.status, headers: back });
}
