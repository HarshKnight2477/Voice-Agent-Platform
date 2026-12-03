"use client";

import { useQuery } from "@tanstack/react-query";
import { PhoneCall } from "lucide-react";
import { Badge, Card, EmptyState, PageHeader, Skeleton } from "@/components/ui/card";
import { useOrgKey } from "@/features/agents/queries";
import { api, unwrap } from "@/lib/api/client";

/** A simple call list. The full call inspector (timeline, recording, costs) is Phase 7. */
export default function CallsPage() {
  const org = useOrgKey();
  const calls = useQuery({
    queryKey: [org, "calls"],
    queryFn: async () => unwrap(await api.GET("/api/v1/calls", { params: { query: { limit: 50 } } })),
  });
  return (
    <div className="space-y-8">
      <PageHeader title="Calls" description="Recent calls to and from your agents, including test calls." />
      {calls.isLoading && <Skeleton className="h-40" />}
      {calls.data?.data.length === 0 && <EmptyState icon={<PhoneCall className="size-6" />} title="No calls yet" body="Calls appear here as soon as they start. Try a test call from any agent." />}
      {calls.data?.data.length ? (
        <Card>
          <ul className="divide-y divide-border text-sm">
            {calls.data.data.map((c) => (
              <li key={c.id} className="flex flex-wrap items-center justify-between gap-2 py-2">
                <span>
                  <span className="font-medium">
                    {c.direction === "test" ? "Test call" : c.direction === "inbound" ? "Incoming call" : "Outgoing call"}
                  </span>
                  <span className="block text-muted">
                    {new Date(c.created_at).toLocaleString()}
                    {c.duration_seconds != null && ` · ${Math.round(c.duration_seconds)} s`} · {c.turns} turns
                  </span>
                </span>
                <Badge tone={c.status === "completed" ? "success" : c.status === "failed" ? "danger" : c.status === "transferred" ? "primary" : "neutral"}>
                  {c.status.replace("_", " ")}
                </Badge>
              </li>
            ))}
          </ul>
        </Card>
      ) : null}
    </div>
  );
}
