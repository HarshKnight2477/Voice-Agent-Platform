import { describe, expect, it } from "vitest";
import { contentSecurityPolicy } from "@/lib/csp";

const part = (policy: string, name: string) => policy.split("; ").find((p) => p.startsWith(`${name} `));

describe("contentSecurityPolicy", () => {
  it("runs only scripts with the nonce", () => {
    const scripts = part(contentSecurityPolicy("abc", undefined, false), "script-src");
    expect(scripts).toBe("script-src 'self' 'nonce-abc' 'strict-dynamic'");
  });

  it("connects only to this site and LiveKit", () => {
    const connect = (url?: string) => part(contentSecurityPolicy("abc", url, false), "connect-src");
    expect(connect()).toBe("connect-src 'self'");
    expect(connect("wss://calls.example.com")).toBe("connect-src 'self' https://calls.example.com wss://calls.example.com");
    expect(connect("wss://mine.livekit.cloud")).toBe("connect-src 'self' https://*.livekit.cloud wss://*.livekit.cloud");
    expect(connect("wss://livekit.cloud.evil.com")).toContain("wss://livekit.cloud.evil.com");
    expect(connect("nonsense; script-src *")).toBe("connect-src 'self'");
  });
});
