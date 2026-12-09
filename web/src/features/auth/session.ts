"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, ApiError, unwrap } from "@/lib/api/client";
import type { components } from "@/lib/api/schema";

export type Me = components["schemas"]["MeResponse"];

export const meKey = ["me"] as const;

/** The signed-in user, their active organization, role and permissions (null = signed out). */
export function useMe() {
  return useQuery({
    queryKey: meKey,
    queryFn: async (): Promise<Me | null> => {
      try {
        return unwrap(await api.GET("/api/v1/me"));
      } catch (err) {
        if (err instanceof ApiError && err.status === 401) return null;
        throw err;
      }
    },
    staleTime: 60_000,
  });
}

/** Who can create an account here: anyone, people on a list, or only invited people. */
export function useSignupOptions() {
  return useQuery({
    queryKey: ["signup-options"],
    queryFn: async () => unwrap(await api.GET("/api/v1/auth/signup-options")),
    staleTime: 60_000,
  });
}

export function can(me: Me | null | undefined, permission: string): boolean {
  return Boolean(me?.permissions.includes(permission as Me["permissions"][number]));
}

export function useSignOut() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async () => unwrap(await api.POST("/api/v1/auth/logout")),
    // Drop every cached query: nothing from this account may show for the next one.
    onSettled: () => qc.clear(),
  });
}
