"use client";

// For whoever runs the platform: the online services it uses and who may sign up.

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useMe } from "@/features/auth/session";
import { api, unwrap } from "@/lib/api/client";
import type { components } from "@/lib/api/schema";

export type Services = components["schemas"]["ServicesOut"];
export type Vendor = components["schemas"]["VendorOut"];
export type JobState = components["schemas"]["JobOut"];
export type Job = JobState["job"];
export type TestResult = components["schemas"]["ServiceTestOut"];
export type PlatformSettings = components["schemas"]["PlatformSettingsOut"];

export const JOB_TEXT: Record<Job, { title: string; about: string; verb: string }> = {
  listen: { title: "Listening", about: "Turns what callers say into text.", verb: "listening" },
  speak: { title: "Speaking", about: "Gives your agents their voices.", verb: "speaking" },
  think: { title: "Thinking", about: "Works out what to say and what to do.", verb: "thinking" },
  search: { title: "Document search", about: "Finds answers in the documents businesses add.", verb: "document search" },
};

/** What a model is billed by. Only asked for models whose price isn't known. */
export const PRICES: Record<Job, { key: string; label: string }[]> = {
  listen: [{ key: "stt_minutes", label: "US$ per minute" }],
  speak: [{ key: "tts_characters", label: "US$ per 1,000 characters" }],
  think: [
    { key: "llm_input_tokens", label: "US$ per 1M tokens in" },
    { key: "llm_output_tokens", label: "US$ per 1M tokens out" },
  ],
  search: [],
};

const key = (userId: string | undefined, what: string) => ["platform", userId ?? "none", what];

export function usePlatform<T>(what: string, queryFn: () => Promise<T>, enabled = true) {
  const { data: me } = useMe();
  return useQuery({ queryKey: key(me?.user_id, what), queryFn, enabled: enabled && Boolean(me?.is_operator) });
}

export const useServices = () => usePlatform("services", async () => unwrap(await api.GET("/api/v1/platform/services")));

export const usePlatformSettings = () =>
  usePlatform("settings", async () => unwrap(await api.GET("/api/v1/platform/settings")));

export const useChanges = () => usePlatform("events", async () => unwrap(await api.GET("/api/v1/platform/events")));

/** The models a connected service says it has, to pick from while typing. */
export const useModelNames = (vendor: string, enabled: boolean) =>
  usePlatform(
    `models:${vendor}`,
    async () => unwrap(await api.GET("/api/v1/platform/connections/{vendor}/models", { params: { path: { vendor } } })),
    enabled,
  );

export function useRefreshPlatform() {
  const qc = useQueryClient();
  return async () => {
    await qc.invalidateQueries({ queryKey: ["platform"] });
    // Voices on offer to businesses depend on the service that speaks.
    await qc.invalidateQueries({ predicate: (q) => q.queryKey.includes("voices") });
  };
}
