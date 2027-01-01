"use client";

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useOrgKey } from "@/features/agents/queries";
import { api, ApiError, unwrap } from "@/lib/api/client";
import type { components } from "@/lib/api/schema";

export type Provider = components["schemas"]["ProviderOut"];
export type Connection = components["schemas"]["IntegrationOut"];
export type Booking = components["schemas"]["BookingOut"];
export type SentMessage = components["schemas"]["MessageOut"];
export type McpTool = components["schemas"]["McpToolOut"];

export function useProviders() {
  const org = useOrgKey();
  return useQuery({
    queryKey: [org, "integrations", "providers"],
    queryFn: async () => unwrap(await api.GET("/api/v1/integrations/providers")),
    staleTime: 5 * 60_000,
  });
}

export function useConnections() {
  const org = useOrgKey();
  return useQuery({
    queryKey: [org, "integrations", "list"],
    queryFn: async () => unwrap(await api.GET("/api/v1/integrations")),
  });
}

/** Re-fetch everything that depends on connections (tools catalog, agent warnings too). */
export function useRefreshIntegrations() {
  const org = useOrgKey();
  const qc = useQueryClient();
  return () =>
    Promise.all([
      qc.invalidateQueries({ queryKey: [org, "integrations"] }),
      qc.invalidateQueries({ queryKey: [org, "tools"] }),
    ]);
}

export function useBookings(fromIso: string, days: number) {
  const org = useOrgKey();
  return useQuery({
    queryKey: [org, "bookings", fromIso, days],
    queryFn: async () =>
      unwrap(await api.GET("/api/v1/bookings", { params: { query: { from: fromIso, days } } })),
    refetchInterval: 30_000,
  });
}

/** The booking made on a call, if there was one. */
export function useBookingOfCall(callId: string): Booking | undefined {
  const org = useOrgKey();
  return useQuery({
    queryKey: [org, "bookings", "of-call", callId],
    queryFn: async () => unwrap(await api.GET("/api/v1/bookings", { params: { query: { call_id: callId } } })),
  }).data?.[0];
}

/** Who can be booked, holidays and the business's time zone, for the calendar view. */
export function useBookingCalendar() {
  const org = useOrgKey();
  return useQuery({
    queryKey: [org, "bookings", "calendar"],
    queryFn: async () => unwrap(await api.GET("/api/v1/bookings/calendar")),
  });
}

export function useSentMessages() {
  const org = useOrgKey();
  return useQuery({
    queryKey: [org, "outbound-messages"],
    queryFn: async () => unwrap(await api.GET("/api/v1/outbound-messages")),
    refetchInterval: 30_000,
  });
}

export function problemText(err: unknown): string {
  if (err instanceof ApiError) {
    return err.problem.errors?.[0]?.message ?? err.problem.detail ?? err.problem.title;
  }
  return "Something went wrong. Try again.";
}
