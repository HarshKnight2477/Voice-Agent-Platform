"use client";

import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useOrgKey } from "@/features/agents/queries";
import { can, useMe } from "@/features/auth/session";
import { api, unwrap } from "@/lib/api/client";
import type { components } from "@/lib/api/schema";

export type CallerMessage = components["schemas"]["CallerMessageOut"];
export type MessageStatus = CallerMessage["status"];

export function useMessageSummary() {
  const org = useOrgKey();
  const { data: me } = useMe();
  return useQuery({
    queryKey: [org, "messages", "summary"],
    enabled: can(me, "calls.transcript.read"),
    queryFn: async () => unwrap(await api.GET("/api/v1/messages/summary")),
    refetchInterval: 30_000,
  });
}

export function useCallerMessages(status: MessageStatus) {
  const org = useOrgKey();
  return useInfiniteQuery({
    queryKey: [org, "messages", "list", status],
    initialPageParam: null as string | null,
    queryFn: async ({ pageParam }) =>
      unwrap(
        await api.GET("/api/v1/messages", {
          params: { query: { status, limit: 25, ...(pageParam ? { cursor: pageParam } : {}) } },
        }),
      ),
    getNextPageParam: (last) => last.next_cursor ?? null,
    refetchInterval: 30_000,
  });
}

export function useMarkMessage() {
  const org = useOrgKey();
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async ({ id, status }: { id: string; status: MessageStatus }) =>
      unwrap(await api.PATCH("/api/v1/messages/{message_id}", { params: { path: { message_id: id } }, body: { status } })),
    onSuccess: () => qc.invalidateQueries({ queryKey: [org, "messages"] }),
  });
}
