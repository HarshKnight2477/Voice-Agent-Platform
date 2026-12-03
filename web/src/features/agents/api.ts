"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useOrgKey } from "@/features/agents/queries";
import { api, unwrap } from "@/lib/api/client";
import type { components } from "@/lib/api/schema";

type DeepRequired<T> = T extends (infer U)[]
  ? DeepRequired<U>[]
  : T extends object
    ? { [K in keyof T]-?: DeepRequired<T[K]> }
    : T;

/** An agent configuration as the API returns it: every field filled in (defaults
 *  included), so editors never deal with missing values. */
export type AgentConfig = DeepRequired<components["schemas"]["AgentConfig"]>;
export type Agent = components["schemas"]["AgentOut"];
export type Draft = Omit<components["schemas"]["DraftOut"], "config"> & { config: AgentConfig };
export type Version = components["schemas"]["VersionSummary"];
export type Voice = components["schemas"]["VoiceOut"];
export type ToolInfo = components["schemas"]["ToolOut"];

export function useAgent(id: string) {
  const org = useOrgKey();
  return useQuery({
    queryKey: [org, "agent", id],
    queryFn: async () =>
      unwrap(await api.GET("/api/v1/agents/{agent_id}", { params: { path: { agent_id: id } } })),
  });
}

export function useDraft(id: string) {
  const org = useOrgKey();
  return useQuery({
    queryKey: [org, "agent", id, "draft"],
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/agents/{agent_id}/configuration", {
          params: { path: { agent_id: id } },
        }),
      ) as Draft,
  });
}

/** Saves the draft. The revision guards against two people overwriting each other. */
export function useSaveDraft(id: string) {
  const org = useOrgKey();
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async ({ revision, config }: { revision: number; config: AgentConfig }) =>
      unwrap(
        await api.PUT("/api/v1/agents/{agent_id}/configuration", {
          params: { path: { agent_id: id } },
          body: { revision, config },
        }),
      ) as Draft,
    onSuccess: (draft) => qc.setQueryData([org, "agent", id, "draft"], draft),
  });
}

export function useVersions(id: string) {
  const org = useOrgKey();
  return useQuery({
    queryKey: [org, "agent", id, "versions"],
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/agents/{agent_id}/versions", {
          params: { path: { agent_id: id }, query: { limit: 50 } },
        }),
      ),
  });
}

export function useCreateVersion(id: string) {
  const org = useOrgKey();
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (change_note: string) =>
      unwrap(
        await api.POST("/api/v1/agents/{agent_id}/versions", {
          params: { path: { agent_id: id } },
          body: { change_note },
        }),
      ),
    onSuccess: () => qc.invalidateQueries({ queryKey: [org, "agent", id] }),
  });
}

export function usePublish(id: string) {
  const org = useOrgKey();
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (versionId: string) =>
      unwrap(
        await api.POST("/api/v1/agents/{agent_id}/versions/{version_id}/publish", {
          params: { path: { agent_id: id, version_id: versionId } },
        }),
      ),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: [org, "agent", id] });
      qc.invalidateQueries({ queryKey: [org, "agents"] });
    },
  });
}

export function useRollback(id: string) {
  const org = useOrgKey();
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (versionId: string) =>
      unwrap(
        await api.POST("/api/v1/agents/{agent_id}/rollback", {
          params: { path: { agent_id: id } },
          body: { version_id: versionId },
        }),
      ),
    onSuccess: () => qc.invalidateQueries({ queryKey: [org, "agent", id] }),
  });
}

export function useVoices() {
  const org = useOrgKey();
  return useQuery({
    queryKey: [org, "voices"],
    queryFn: async () => unwrap(await api.GET("/api/v1/voices")),
    staleTime: 10 * 60_000,
  });
}

export function useKnowledgeBases() {
  const org = useOrgKey();
  return useQuery({
    queryKey: [org, "knowledge-bases"],
    queryFn: async () =>
      unwrap(await api.GET("/api/v1/knowledge-bases", { params: { query: { limit: 100 } } })),
  });
}

export function usePhoneNumbers() {
  const org = useOrgKey();
  return useQuery({
    queryKey: [org, "phone-numbers"],
    queryFn: async () =>
      unwrap(await api.GET("/api/v1/phone-numbers", { params: { query: { limit: 100 } } })),
  });
}

export function useToolCatalog() {
  const org = useOrgKey();
  return useQuery({
    queryKey: [org, "tools"],
    queryFn: async () => unwrap(await api.GET("/api/v1/tools")),
    staleTime: 60_000,
  });
}
