import { afterEach, describe, expect, it, vi } from "vitest";
import { forward } from "@/lib/forward";

const TO = { origin: "https://pc.example.net", secret: "s".repeat(40) };
const answered = (body = "{}", init: ResponseInit = {}) =>
  new Response(body, { ...init, headers: { "x-request-id": "1", ...init.headers } });

afterEach(() => vi.unstubAllGlobals());

describe("forward", () => {
  it("adds the secret and the visitor's address, whatever the visitor sent", async () => {
    const fetched = vi.fn().mockResolvedValue(answered());
    vi.stubGlobal("fetch", fetched);
    const request = new Request("https://site.example/api/v1/agents?x=1", {
      headers: { "x-real-ip": "203.0.113.9", "x-web-client-ip": "1.1.1.1", "x-web-proxy-secret": "guess" },
    });
    expect((await forward(request, TO)).status).toBe(200);
    const [url, init] = fetched.mock.calls[0];
    expect(url).toBe("https://pc.example.net/api/v1/agents?x=1");
    expect(init.headers.get("x-web-client-ip")).toBe("203.0.113.9");
    expect(init.headers.get("x-web-proxy-secret")).toBe(TO.secret);
  });

  it("keeps both cookies and never sends the secret back", async () => {
    const back = answered("{}", { status: 201 });
    back.headers.append("set-cookie", "a=1; Secure");
    back.headers.append("set-cookie", "b=2; Secure");
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(back));
    const answer = await forward(new Request("https://s.example/api/v1/x", { method: "POST", body: "{}" }), TO);
    expect(answer.status).toBe(201);
    expect(answer.headers.getSetCookie()).toHaveLength(2);
    expect([...answer.headers.values()].join()).not.toContain(TO.secret);
  });

  it("says the server is off when it can't be reached, or only the tunnel answers", async () => {
    const request = () => new Request("https://s.example/api/v1/x");
    for (const reply of [vi.fn().mockRejectedValue(new TypeError()), vi.fn().mockResolvedValue(new Response("bad gateway", { status: 502 }))]) {
      vi.stubGlobal("fetch", reply);
      const answer = await forward(request(), TO);
      expect(answer.status).toBe(503);
      expect((await answer.json()).code).toBe("server_off");
    }
    expect((await forward(request(), {})).status).toBe(503);
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response("oops", { status: 500 })));
    expect((await forward(request(), TO)).status).toBe(500);
  });
});
