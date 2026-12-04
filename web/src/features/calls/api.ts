"use client";

import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { useOrgKey } from "@/features/agents/queries";
import { api, ApiError, unwrap } from "@/lib/api/client";
import type { components, paths } from "@/lib/api/schema";

export type CallSummary = components["schemas"]["CallSummary"];
export type CallDetail = components["schemas"]["CallDetail"];
export type CallFilters = NonNullable<paths["/api/v1/calls"]["get"]["parameters"]["query"]>;
export type Outcome = NonNullable<CallFilters["outcome"]>;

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

/** The business's time zone: every time on the calls pages is shown in it. */
export function useOrgTimezone(): string | undefined {
  const org = useOrgKey();
  const q = useQuery({
    queryKey: [org, "organization"],
    queryFn: async () => unwrap(await api.GET("/api/v1/organizations/current")),
    staleTime: 5 * 60_000,
  });
  return q.data?.timezone;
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
