"use client";

import { ChevronRight, PhoneCall, Search } from "lucide-react";
import Link from "next/link";
import { useMemo, useState } from "react";
import { Button } from "@/components/ui/button";
import { Badge, Card, EmptyState, PageHeader, Skeleton } from "@/components/ui/card";
import { Input, Select } from "@/components/ui/field";
import { useAgents } from "@/features/agents/queries";
import {
  DIRECTION_LABEL,
  OUTCOME_LABEL,
  type CallFilters,
  type CallSummary,
  type Outcome,
  formatCost,
  formatDuration,
  formatMs,
  formatWhen,
  statusTone,
  useCallHistory,
  useOrgTimezone,
} from "@/features/calls/api";
import { RetentionCard } from "@/features/calls/retention-card";

const PERIODS = { today: "Today", "7d": "Last 7 days", "30d": "Last 30 days", all: "All time" } as const;
type Period = keyof typeof PERIODS;

function since(period: Period): string | undefined {
  if (period === "all") return undefined;
  const d = new Date();
  d.setHours(0, 0, 0, 0);
  if (period === "7d") d.setDate(d.getDate() - 6);
  if (period === "30d") d.setDate(d.getDate() - 29);
  return d.toISOString();
}

export default function CallsPage() {
  const tz = useOrgTimezone();
  const agents = useAgents();
  const [agentId, setAgentId] = useState("");
  const [direction, setDirection] = useState("");
  const [outcome, setOutcome] = useState("");
  const [period, setPeriod] = useState<Period>("30d");
  const [number, setNumber] = useState("");

  const filters = useMemo<CallFilters>(() => {
    const f: CallFilters = {};
    if (agentId) f.agent_id = agentId;
    if (direction) f.direction = direction as CallFilters["direction"];
    if (outcome) f.outcome = outcome as Outcome;
    const from = since(period);
    if (from) f.since = from;
    if (number.replace(/\D/g, "").length >= 3) f.number = number;
    return f;
  }, [agentId, direction, outcome, period, number]);
  const history = useCallHistory(filters);
  const calls = history.data?.pages.flatMap((p) => p.data) ?? [];
  const agentName = new Map((agents.data?.data ?? []).map((a) => [a.id, a.name]));
  const filtered = Object.keys(filters).some((k) => k !== "since") || period !== "30d";

  return (
    <div className="space-y-6">
      <PageHeader
        title="Calls"
        description={`Every call to and from your agents, including test calls. Times are in ${tz ?? "your business's time zone"}.`}
      />
      <Card className="grid gap-3 p-4 sm:grid-cols-2 lg:grid-cols-5">
        <label className="space-y-1 text-sm">
          <span className="text-muted">Agent</span>
          <Select aria-label="Agent" value={agentId} onChange={(e) => setAgentId(e.target.value)}>
            <option value="">All agents</option>
            {(agents.data?.data ?? []).map((a) => (
              <option key={a.id} value={a.id}>
                {a.name}
              </option>
            ))}
          </Select>
        </label>
        <label className="space-y-1 text-sm">
          <span className="text-muted">Type</span>
          <Select aria-label="Type" value={direction} onChange={(e) => setDirection(e.target.value)}>
            <option value="">All calls</option>
            {Object.entries(DIRECTION_LABEL).map(([k, v]) => (
              <option key={k} value={k}>
                {v}
              </option>
            ))}
          </Select>
        </label>
        <label className="space-y-1 text-sm">
          <span className="text-muted">Result</span>
          <Select aria-label="Result" value={outcome} onChange={(e) => setOutcome(e.target.value)}>
            <option value="">Any result</option>
            {Object.entries(OUTCOME_LABEL).map(([k, v]) => (
              <option key={k} value={k}>
                {v}
              </option>
            ))}
          </Select>
        </label>
        <label className="space-y-1 text-sm">
          <span className="text-muted">When</span>
          <Select aria-label="When" value={period} onChange={(e) => setPeriod(e.target.value as Period)}>
            {Object.entries(PERIODS).map(([k, v]) => (
              <option key={k} value={k}>
                {v}
              </option>
            ))}
          </Select>
        </label>
        <label className="space-y-1 text-sm">
          <span className="text-muted">Phone number</span>
          <div className="relative">
            <Search className="pointer-events-none absolute top-1/2 left-3 size-4 -translate-y-1/2 text-muted" />
            <Input
              aria-label="Phone number"
              inputMode="tel"
              placeholder="Part of a number"
              className="pl-9"
              value={number}
              onChange={(e) => setNumber(e.target.value)}
            />
          </div>
        </label>
      </Card>

      {history.isLoading && <Skeleton className="h-60" />}
      {history.isError && (
        <Card className="text-sm text-danger" role="alert">
          The calls couldn&apos;t be loaded. Try again in a moment.
        </Card>
      )}
      {history.isSuccess && calls.length === 0 && (
        <EmptyState
          icon={<PhoneCall className="size-6" />}
          title={filtered ? "No calls match these filters" : "No calls yet"}
          body={
            filtered
              ? "Try a longer time range or clear a filter."
              : "Calls appear here as soon as they start. Try a test call from any agent."
          }
        />
      )}
      {calls.length > 0 && (
        <Card className="p-0">
          <ul className="divide-y divide-border">
            {calls.map((c) => (
              <CallRow key={c.id} call={c} agent={agentName.get(c.agent_id)} tz={tz} />
            ))}
          </ul>
        </Card>
      )}
      {history.hasNextPage && (
        <div className="flex justify-center">
          <Button variant="secondary" onClick={() => history.fetchNextPage()} disabled={history.isFetchingNextPage}>
            {history.isFetchingNextPage ? "Loading..." : "Show more calls"}
          </Button>
        </div>
      )}
      <RetentionCard />
    </div>
  );
}

function CallRow({ call: c, agent, tz }: { call: CallSummary; agent?: string; tz?: string }) {
  const who = c.direction === "outbound" ? c.to_number : c.from_number;
  return (
    <li>
      <Link
        href={`/calls/${c.id}`}
        className="flex flex-wrap items-center gap-x-4 gap-y-1 px-5 py-3 text-sm transition-colors hover:bg-surface-2/60"
      >
        <span className="min-w-0 flex-1">
          <span className="font-medium">
            {DIRECTION_LABEL[c.direction] ?? "Call"}
            {who ? ` · ${who}` : ""}
          </span>
          <span className="block text-muted">
            {formatWhen(c.created_at, tz)} · {agent ?? "Agent"} · {formatDuration(c.duration_seconds)} · {c.turns}{" "}
            {c.turns === 1 ? "turn" : "turns"}
            {c.avg_response_ms != null ? ` · replies in ${formatMs(c.avg_response_ms)}` : ""}
          </span>
        </span>
        {c.cost_usd != null && (
          <span className="text-muted tabular-nums" title="What the providers charge for this call">
            {formatCost(c.cost_usd)}
          </span>
        )}
        {c.outcome && c.outcome in OUTCOME_LABEL && <Badge tone={c.outcome === "task_completed" ? "success" : "neutral"}>{OUTCOME_LABEL[c.outcome as Outcome] ?? c.outcome}</Badge>}
        <Badge tone={statusTone(c.status)}>{c.status.replace("_", " ")}</Badge>
        <ChevronRight aria-hidden className="size-4 text-muted" />
      </Link>
    </li>
  );
}
