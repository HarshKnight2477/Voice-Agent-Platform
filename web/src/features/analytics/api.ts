"use client";

import { useQuery } from "@tanstack/react-query";
import { useOrgKey } from "@/features/agents/queries";
import { api, unwrap } from "@/lib/api/client";
import type { components } from "@/lib/api/schema";

export type CallAnalytics = components["schemas"]["CallAnalytics"];
export type CallStats = components["schemas"]["CallStats"];

export function useCallAnalytics(days: number, agentId?: string) {
  const org = useOrgKey();
  return useQuery({
    queryKey: [org, "analytics", "calls", days, agentId ?? null],
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/analytics/calls", {
          params: { query: { days, ...(agentId ? { agent_id: agentId } : {}) } },
        }),
      ),
    refetchInterval: 60_000,
  });
}

export function percent(rate: number | null | undefined): string {
  return rate == null ? "-" : `${Math.round(rate * 100)}%`;
}
