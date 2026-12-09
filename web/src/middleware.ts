import { NextResponse, type NextRequest } from "next/server";
import { contentSecurityPolicy } from "@/lib/csp";

export function middleware(request: NextRequest) {
  const nonce = btoa(crypto.randomUUID());
  const policy = contentSecurityPolicy(
    nonce,
    process.env.LIVEKIT_PUBLIC_URL || process.env.LIVEKIT_URL,
    process.env.NODE_ENV === "development",
  );
  // Next.js reads the nonce from the request's policy and puts it on its own scripts.
  const headers = new Headers(request.headers);
  headers.set("Content-Security-Policy", policy);
  const response = NextResponse.next({ request: { headers } });
  response.headers.set("Content-Security-Policy", policy);
  return response;
}

export const config = {
  runtime: "nodejs", // reads the settings when it runs, not when it is built
  matcher: [{ source: "/((?!api/|_next/static|_next/image|favicon.ico).*)" }],
};
