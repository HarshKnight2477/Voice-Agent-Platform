import { usePhoneNumbers, type Agent } from "@/features/agents/api";

type NumberRow = { agent_id?: string | null; status: string };

/** Published isn't the same as reachable: without a connected number nobody can call it. */
export type LiveState = "answering" | "published" | "draft";

export function liveState(agent: Pick<Agent, "id" | "published_version_id">, numbers: NumberRow[] | undefined): LiveState {
  if (!agent.published_version_id) return "draft";
  return numbers?.some((n) => n.agent_id === agent.id && n.status === "active") ? "answering" : "published";
}

export const LIVE_LABEL: Record<LiveState, string> = {
  answering: "Answering calls",
  published: "Published, no phone number yet",
  draft: "Not live yet",
};

export function useLiveState(): (agent: Pick<Agent, "id" | "published_version_id">) => LiveState {
  const numbers = usePhoneNumbers().data?.data;
  return (agent) => liveState(agent, numbers);
}
