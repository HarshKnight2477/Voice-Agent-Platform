"use client";

import { useQuery } from "@tanstack/react-query";
import { BRAND } from "@/lib/brand";
import { SERVER_OFF } from "@/lib/forward";

async function isOff(): Promise<boolean> {
  const answer = await fetch("/api/v1/auth/signup-options", { cache: "no-store" });
  if (answer.status !== 503) return false;
  const body = (await answer.json().catch(() => ({}))) as { code?: string };
  return body.code === SERVER_OFF;
}

/** Covers the page while the computer that runs the API is off, and goes away when it is back. */
export function ServerOff() {
  const { data: off } = useQuery({
    queryKey: ["server-off"],
    queryFn: isOff,
    staleTime: Infinity,
    refetchInterval: (query) => (query.state.data ? 20_000 : false),
  });
  if (!off) return null;
  return (
    <div role="alert" className="fixed inset-0 z-50 flex items-center justify-center bg-bg p-6 text-center">
      <div className="max-w-md space-y-3">
        <h1 className="font-display text-2xl font-semibold">{BRAND.name} is switched off right now</h1>
        <p className="text-muted">
          The server isn&apos;t running at the moment. This page opens by itself as soon as it is back.
        </p>
      </div>
    </div>
  );
}
