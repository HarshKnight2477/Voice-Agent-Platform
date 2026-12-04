"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useOrgKey } from "@/features/agents/queries";
import { ApiError, api, unwrap } from "@/lib/api/client";
import type { components } from "@/lib/api/schema";

export type Scenario = components["schemas"]["ScenarioOut"];
export type ScenarioIn = components["schemas"]["ScenarioIn"];
export type Expectations = components["schemas"]["Expectations"];
export type Outcome = NonNullable<Expectations["outcome"]>;
export type TestRun = components["schemas"]["TestRunOut"];
export type TestRunDetail = components["schemas"]["TestRunDetail"];
export type ScenarioResult = components["schemas"]["ScenarioResultOut"];

export const OUTCOME_LABEL: Record<Outcome, string> = {
  task_completed: "Task done (booked, ordered...)",
  message_taken: "Message taken",
  transferred: "Passed to a person",
  answered: "Question answered",
  no_conversation: "No conversation",
};

export const RUN_STATUS: Record<string, { label: string; tone: "neutral" | "success" | "danger" | "warning" | "primary" }> = {
  queued: { label: "Waiting to start", tone: "neutral" },
  running: { label: "Running", tone: "primary" },
  passed: { label: "All passed", tone: "success" },
  failed: { label: "Some failed", tone: "danger" },
  error: { label: "Couldn't run", tone: "warning" },
};

export const isActive = (run?: { status: string } | null) => run?.status === "queued" || run?.status === "running";

export function toolLabel(name: string): string {
  const s = name.replace(/_/g, " ");
  return s.charAt(0).toUpperCase() + s.slice(1);
}

export function errorText(err: unknown, fallback = "Something went wrong."): string {
  if (!(err instanceof ApiError)) return fallback;
  return err.problem.errors?.[0]?.message ?? err.problem.detail ?? err.problem.title;
}

function useKeys(agentId: string) {
  const org = useOrgKey();
  return {
    scenarios: [org, "agent", agentId, "tests"] as const,
    runs: [org, "agent", agentId, "test-runs"] as const,
    run: (runId: string) => [org, "agent", agentId, "test-runs", runId] as const,
  };
}

const path = (agentId: string) => ({ params: { path: { agent_id: agentId } } });

export function useScenarios(agentId: string) {
  const keys = useKeys(agentId);
  return useQuery({
    queryKey: keys.scenarios,
    queryFn: async () => unwrap(await api.GET("/api/v1/agents/{agent_id}/tests", path(agentId))),
  });
}

export function useSaveScenario(agentId: string) {
  const keys = useKeys(agentId);
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async ({ id, body }: { id?: string; body: ScenarioIn }) =>
      id
        ? unwrap(
            await api.PUT("/api/v1/agents/{agent_id}/tests/{scenario_id}", {
              params: { path: { agent_id: agentId, scenario_id: id } },
              body,
            }),
          )
        : unwrap(await api.POST("/api/v1/agents/{agent_id}/tests", { ...path(agentId), body })),
    onSuccess: () => qc.invalidateQueries({ queryKey: keys.scenarios }),
  });
}

export function useDeleteScenario(agentId: string) {
  const keys = useKeys(agentId);
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (id: string) => {
      unwrap(
        await api.DELETE("/api/v1/agents/{agent_id}/tests/{scenario_id}", {
          params: { path: { agent_id: agentId, scenario_id: id } },
        }),
      );
    },
    onSuccess: () => qc.invalidateQueries({ queryKey: keys.scenarios }),
  });
}

export function useAddStarters(agentId: string) {
  const keys = useKeys(agentId);
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async () => unwrap(await api.POST("/api/v1/agents/{agent_id}/tests/starters", path(agentId))),
    onSuccess: () => qc.invalidateQueries({ queryKey: keys.scenarios }),
  });
}

/** The newest runs. Checks again every few seconds while one is still going. */
export function useTestRuns(agentId: string) {
  const keys = useKeys(agentId);
  return useQuery({
    queryKey: keys.runs,
    queryFn: async () => unwrap(await api.GET("/api/v1/agents/{agent_id}/test-runs", path(agentId))),
    refetchInterval: (q) => (q.state.data?.some(isActive) ? 3000 : false),
  });
}

export function useTestRun(agentId: string, runId: string | null) {
  const keys = useKeys(agentId);
  return useQuery({
    queryKey: keys.run(runId ?? "none"),
    enabled: Boolean(runId),
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/agents/{agent_id}/test-runs/{run_id}", {
          params: { path: { agent_id: agentId, run_id: runId ?? "" } },
        }),
      ),
    refetchInterval: (q) => (isActive(q.state.data) ? 3000 : false),
  });
}

export function useStartRun(agentId: string) {
  const keys = useKeys(agentId);
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (versionId?: string) =>
      unwrap(
        await api.POST("/api/v1/agents/{agent_id}/test-runs", {
          ...path(agentId),
          body: { version_id: versionId ?? null },
        }),
      ),
    onSuccess: () => qc.invalidateQueries({ queryKey: keys.runs }),
  });
}
