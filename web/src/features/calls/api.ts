"use client";

import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { useOrgKey } from "@/features/agents/queries";
import { api, ApiError, unwrap } from "@/lib/api/client";
import type { components, paths } from "@/lib/api/schema";

export type CallSummary = components["schemas"]["CallSummary"];
export type CallDetail = components["schemas"]["CallDetail"];
export type CallFilters = NonNullable<paths["/api/v1/calls"]["get"]["parameters"]["query"]>;
export type Outcome = NonNullable<CallFilters["outcome"]>;
export type UsageLine = components["schemas"]["UsageOut"];

export const OUTCOME_LABEL: Record<Outcome, string> = {
  task_completed: "Task done",
  message_taken: "Message taken",
  transferred: "Transferred",
  answered: "Answered",
  no_conversation: "No conversation",
};

export const DIRECTION_LABEL: Record<string, string> = {
  inbound: "Incoming call",
  outbound: "Outgoing call",
  test: "Test call",
};

export function statusTone(status: string): "success" | "danger" | "primary" | "neutral" {
  return status === "completed" ? "success" : status === "failed" ? "danger" : status === "transferred" ? "primary" : "neutral";
}

export function useOrganization() {
  const org = useOrgKey();
  return useQuery({
    queryKey: [org, "organization"],
    queryFn: async () => unwrap(await api.GET("/api/v1/organizations/current")),
    staleTime: 5 * 60_000,
  });
}

/** The business's time zone: every time on the calls pages is shown in it. */
export function useOrgTimezone(): string | undefined {
  return useOrganization().data?.timezone;
}

export function formatWhen(iso: string, timeZone?: string): string {
  return new Date(iso).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short", timeZone });
}

export function formatClock(iso: string, timeZone?: string): string {
  return new Date(iso).toLocaleTimeString(undefined, {
    hour: "numeric",
    minute: "2-digit",
    second: "2-digit",
    timeZone,
  });
}

export function formatDuration(seconds: number | null | undefined): string {
  if (seconds == null) return "-";
  const s = Math.round(seconds);
  return s < 60 ? `${s}s` : `${Math.floor(s / 60)}m ${String(s % 60).padStart(2, "0")}s`;
}

/** What each kind of usage is called on the call page. */
export const USAGE_LABEL: Record<string, string> = {
  agent_minutes: "Agent time",
  web_minutes: "Browser connection",
  sip_minutes: "Phone connection",
  phone_minutes: "Phone line",
  stt_minutes: "Speech to text",
  tts_characters: "Agent voice",
  llm_input_tokens: "AI model, read",
  llm_cached_tokens: "AI model, read from cache",
  llm_cache_write_tokens: "AI model, saved to cache",
  llm_output_tokens: "AI model, written",
};

export function formatQuantity(u: Pick<UsageLine, "quantity" | "unit">): string {
  if (u.unit === "minutes") {
    return u.quantity < 1 ? `${Math.round(u.quantity * 60)} s` : `${u.quantity.toFixed(1)} min`;
  }
  return `${Math.round(u.quantity).toLocaleString()} ${u.unit}`;
}

/** Small amounts keep enough decimals to be seen: a call often costs a fraction of a cent. */
export function formatCost(usd: number): string {
  if (usd === 0) return "$0.00";
  return usd < 0.01 ? `$${usd.toFixed(4)}` : `$${usd.toFixed(2)}`;
}

export function formatMs(v: number): string {
  return v >= 1000 ? `${(v / 1000).toFixed(1)} s` : `${Math.round(v)} ms`;
}

export function useCallHistory(filters: CallFilters) {
  const org = useOrgKey();
  return useInfiniteQuery({
    queryKey: [org, "calls", "history", filters],
    initialPageParam: null as string | null,
    queryFn: async ({ pageParam }) =>
      unwrap(
        await api.GET("/api/v1/calls", {
          params: { query: { ...filters, limit: 25, ...(pageParam ? { cursor: pageParam } : {}) } },
        }),
      ),
    getNextPageParam: (last) => last.next_cursor ?? null,
  });
}

export function useCall(callId: string) {
  const org = useOrgKey();
  return useQuery({
    queryKey: [org, "calls", callId],
    queryFn: async () =>
      unwrap(await api.GET("/api/v1/calls/{call_id}", { params: { path: { call_id: callId } } })),
    // A call that is still going keeps updating.
    refetchInterval: (q) => (q.state.data && ["created", "in_progress"].includes(q.state.data.status) ? 3000 : false),
  });
}

export function useRecording(callId: string, enabled: boolean) {
  const org = useOrgKey();
  return useQuery({
    queryKey: [org, "calls", callId, "recording"],
    enabled,
    retry: false,
    queryFn: async () => {
      try {
        return unwrap(
          await api.GET("/api/v1/calls/{call_id}/recording", { params: { path: { call_id: callId } } }),
        );
      } catch (err) {
        if (err instanceof ApiError && (err.status === 404 || err.status === 403)) return null;
        throw err;
      }
    },
    refetchInterval: (q) => (q.state.data && q.state.data.status !== "ready" && q.state.data.status !== "failed" ? 5000 : false),
  });
}
