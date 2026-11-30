"use client";

import { useQuery } from "@tanstack/react-query";
import { useMe } from "@/features/auth/session";
import { api, unwrap } from "@/lib/api/client";

/** Query keys always start with the organization, so switching accounts never shows
 *  another business's data from the cache. */
export function useOrgKey() {
  const { data: me } = useMe();
  return me?.active_organization_id ?? "none";
}

export function useAgents() {
  const org = useOrgKey();
  return useQuery({
    queryKey: [org, "agents"],
    queryFn: async () => unwrap(await api.GET("/api/v1/agents", { params: { query: { limit: 100 } } })),
  });
}

export function useTemplates() {
  const org = useOrgKey();
  return useQuery({
    queryKey: [org, "agent-templates"],
    queryFn: async () => unwrap(await api.GET("/api/v1/agent-templates")),
    staleTime: 5 * 60_000,
  });
}
