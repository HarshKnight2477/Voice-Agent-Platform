"use client";

import { BarChart3 } from "lucide-react";
import Link from "next/link";
import { useState } from "react";
import { type Bar, BarChart } from "@/components/charts/bar-chart";
import { Card, EmptyState, PageHeader, Skeleton, StatCard } from "@/components/ui/card";
import { Select } from "@/components/ui/field";
import { useAgents } from "@/features/agents/queries";
import { type CallStats, percent, useCallAnalytics } from "@/features/analytics/api";
import { formatCost, formatDuration, formatMs } from "@/features/calls/api";

const PERIODS = { 1: "Today", 7: "Last 7 days", 30: "Last 30 days", 90: "Last 90 days" } as const;

const RESULTS: { key: keyof CallStats; label: string }[] = [
  { key: "tasks_completed", label: "Task done (booked, ordered...)" },
  { key: "messages_taken", label: "Message taken" },
  { key: "answered", label: "Questions answered" },
  { key: "transferred", label: "Passed to a person" },
  { key: "no_conversation", label: "No conversation" },
  { key: "no_result", label: "No result saved (older calls)" },
];

function dayLabel(day: string, long = false): string {
  // A calendar day (no time): format it as is, without shifting time zones.
  const d = new Date(`${day}T00:00:00Z`);
  return d.toLocaleDateString(undefined, {
    timeZone: "UTC",
    day: "numeric",
    month: "short",
    ...(long ? { weekday: "short" } : {}),
  });
}

export default function AnalyticsPage() {
  const agents = useAgents();
  const [days, setDays] = useState(30);
  const [agentId, setAgentId] = useState("");
  const q = useCallAnalytics(days, agentId || undefined);
  const a = q.data;
  const t = a?.totals;

  const bars: Bar[] = (a?.by_day ?? []).map((d) => ({
    key: d.day,
    label: dayLabel(d.day),
    value: d.calls,
    details: [
      dayLabel(d.day, true),
      `${d.calls} ${d.calls === 1 ? "call" : "calls"}`,
      ...(d.conversations ? [`${percent(d.success_rate)} success`] : []),
      ...(d.transferred ? [`${d.transferred} passed to a person`] : []),
      ...(d.avg_response_ms != null ? [`Replies in ${formatMs(d.avg_response_ms)}`] : []),
    ],
  }));

  return (
    <div className="space-y-6">
      <PageHeader
        title="Analytics"
        description={`How your agents handled real calls. Test calls aren't counted.${a ? ` Days are in ${a.timezone}.` : ""}`}
      />
      <Card className="grid gap-3 p-4 sm:grid-cols-2 lg:max-w-xl">
        <label className="space-y-1 text-sm">
          <span className="text-muted">Period</span>
          <Select aria-label="Period" value={days} onChange={(e) => setDays(Number(e.target.value))}>
            {Object.entries(PERIODS).map(([k, v]) => (
              <option key={k} value={k}>
                {v}
              </option>
            ))}
          </Select>
        </label>
        <label className="space-y-1 text-sm">
          <span className="text-muted">Agent</span>
          <Select aria-label="Agent" value={agentId} onChange={(e) => setAgentId(e.target.value)}>
            <option value="">All agents</option>
            {(agents.data?.data ?? []).map((ag) => (
              <option key={ag.id} value={ag.id}>
                {ag.name}
              </option>
            ))}
          </Select>
        </label>
      </Card>

      {q.isLoading && <Skeleton className="h-72" />}
      {q.isError && (
        <Card className="text-sm text-danger" role="alert">
          The numbers couldn&apos;t be loaded. Try again in a moment.
        </Card>
      )}
      {t && t.calls === 0 && (
        <EmptyState
          icon={<BarChart3 className="size-6" />}
          title="No calls in this period"
          body="Numbers appear here once callers ring your agents. Test calls are left out."
        />
      )}
      {a && t && t.calls > 0 && (
        <>
          <section aria-label="Totals" className="grid gap-4 sm:grid-cols-2 xl:grid-cols-3">
            <StatCard label="Calls" value={t.calls.toLocaleString()} hint={`${t.conversations} with a conversation`} />
            <StatCard
              label="Success rate"
              value={percent(t.success_rate)}
              hint="Conversations where the agent got the task done or took a message"
            />
            <StatCard
              label="Passed to a person"
              value={t.transferred.toLocaleString()}
              hint={t.conversations ? `${percent(t.transferred / t.conversations)} of conversations` : "No conversations yet"}
            />
            <StatCard
              label="Average call"
              value={formatDuration(t.avg_duration_seconds)}
              hint={`${t.total_minutes.toLocaleString()} minutes in total`}
            />
            <StatCard
              label="Agent response"
              value={t.avg_response_ms != null ? formatMs(t.avg_response_ms) : "-"}
              hint={
                t.slowest_response_ms != null
                  ? `Average after the caller stops. Slowest ${formatMs(t.slowest_response_ms)}`
                  : "Average after the caller stops speaking"
              }
            />
            {t.cost_usd != null && (
              <StatCard
                label="Cost"
                value={formatCost(t.cost_usd)}
                hint={
                  t.calls_with_cost < t.calls
                    ? `Covers ${t.calls_with_cost} of ${t.calls} calls: older calls have no cost saved`
                    : t.cost_complete === false
                      ? "At least this: some usage has no price set"
                      : `${t.cost_per_call_usd != null ? formatCost(t.cost_per_call_usd) : "-"} per call`
                }
              />
            )}
          </section>

          <div className="grid gap-6 lg:grid-cols-[minmax(0,1.6fr)_minmax(0,1fr)]">
            <Card>
              <h2 className="mb-5 font-display text-lg font-semibold">Calls per day</h2>
              <BarChart bars={bars} label={`Calls per day, ${PERIODS[days as keyof typeof PERIODS]}`} />
              <details className="mt-4 text-sm">
                <summary className="cursor-pointer text-muted hover:text-text">Show as a table</summary>
                <table className="mt-2 w-full text-left tabular-nums">
                  <thead className="text-xs text-muted">
                    <tr>
                      <th className="py-1 font-normal">Day</th>
                      <th className="py-1 font-normal">Calls</th>
                      <th className="py-1 font-normal">Success</th>
                      <th className="py-1 font-normal">To a person</th>
                      <th className="py-1 font-normal">Response</th>
                    </tr>
                  </thead>
                  <tbody>
                    {[...a.by_day].reverse().map((d) => (
                      <tr key={d.day} className="border-t border-border">
                        <td className="py-1">{dayLabel(d.day, true)}</td>
                        <td>{d.calls}</td>
                        <td>{percent(d.success_rate)}</td>
                        <td>{d.transferred}</td>
                        <td>{d.avg_response_ms != null ? formatMs(d.avg_response_ms) : "-"}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </details>
            </Card>
            <Card>
              <h2 className="mb-4 font-display text-lg font-semibold">How calls ended</h2>
              <ul aria-label="How calls ended" className="space-y-3 text-sm">
                {RESULTS.map(({ key, label }) => {
                  const n = Number(t[key] ?? 0);
                  if (key === "no_result" && n === 0) return null;
                  return (
                    <li key={key}>
                      <div className="flex justify-between gap-2">
                        <span>{label}</span>
                        <span className="tabular-nums">
                          {n} <span className="text-muted">({percent(n / t.calls)})</span>
                        </span>
                      </div>
                      <div className="mt-1 h-1.5 overflow-hidden rounded-full bg-surface-2">
                        <div className="h-full rounded-full bg-primary" style={{ width: `${(n / t.calls) * 100}%` }} />
                      </div>
                    </li>
                  );
                })}
              </ul>
              {t.failed > 0 && <p className="mt-4 text-xs text-muted">{t.failed} calls failed to connect.</p>}
            </Card>
          </div>

          <Card className="overflow-x-auto p-0">
            <h2 className="px-5 pt-5 font-display text-lg font-semibold">By agent</h2>
            <table className="mt-3 w-full text-left text-sm tabular-nums">
              <thead className="text-xs text-muted">
                <tr>
                  <th className="px-5 py-2 font-normal">Agent</th>
                  <th className="px-3 py-2 font-normal">Calls</th>
                  <th className="px-3 py-2 font-normal">Success rate</th>
                  <th className="px-3 py-2 font-normal">To a person</th>
                  <th className="px-3 py-2 font-normal">Average call</th>
                  <th className="px-3 py-2 font-normal">Response</th>
                  {t.cost_usd != null && <th className="px-3 py-2 font-normal">Cost</th>}
                </tr>
              </thead>
              <tbody>
                {a.by_agent.map((g) => (
                  <tr key={g.agent_id} className="border-t border-border">
                    <td className="px-5 py-2.5 font-medium">
                      <Link href={`/agents/${g.agent_id}`} className="hover:underline">
                        {g.agent_name}
                      </Link>
                    </td>
                    <td className="px-3">{g.calls}</td>
                    <td className="px-3">{percent(g.success_rate)}</td>
                    <td className="px-3">{g.transferred}</td>
                    <td className="px-3">{formatDuration(g.avg_duration_seconds)}</td>
                    <td className="px-3">{g.avg_response_ms != null ? formatMs(g.avg_response_ms) : "-"}</td>
                    {t.cost_usd != null && <td className="px-3">{g.cost_usd != null ? formatCost(g.cost_usd) : "-"}</td>}
                  </tr>
                ))}
              </tbody>
            </table>
          </Card>
        </>
      )}
    </div>
  );
}
