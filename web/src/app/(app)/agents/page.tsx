"use client";

import { Bot, Plus } from "lucide-react";
import Link from "next/link";
import { AgentAvatar } from "@/components/brand/agent-avatar";
import { Button } from "@/components/ui/button";
import { Alert, Badge, Card, EmptyState, PageHeader, Skeleton } from "@/components/ui/card";
import { useLiveState } from "@/features/agents/live";
import { useAgents, useTemplates } from "@/features/agents/queries";
import { can, useMe } from "@/features/auth/session";

export default function AgentsPage() {
  const { data: me } = useMe();
  const stateOf = useLiveState();
  const agents = useAgents();
  const templates = useTemplates();
  const canCreate = can(me, "agents.write");
  const templateName = (key?: string | null) => templates.data?.find((t) => t.key === key)?.name;

  return (
    <div className="space-y-8">
      <PageHeader
        title="Agents"
        description="Your AI receptionists. Each one answers calls with its own voice, knowledge and rules."
        actions={
          canCreate && (
            <Link href="/agents/new">
              <Button>
                <Plus className="size-4" aria-hidden /> New agent
              </Button>
            </Link>
          )
        }
      />

      {agents.isLoading && (
        <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
          <Skeleton className="h-36" />
          <Skeleton className="h-36" />
          <Skeleton className="h-36" />
        </div>
      )}
      {agents.isError && <Alert>Couldn&apos;t load your agents. Refresh to try again.</Alert>}
      {agents.data && agents.data.data.length === 0 && (
        <EmptyState
          icon={<Bot className="size-6" />}
          title="No agents yet"
          body="Start from a template for your kind of business: tell it about you, pick a voice, try it, then connect your number."
          action={
            canCreate && (
              <Link href="/agents/new">
                <Button>Create your first agent</Button>
              </Link>
            )
          }
        />
      )}
      {agents.data && agents.data.data.length > 0 && (
        <ul className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
          {agents.data.data.map((a) => {
            const state = stateOf(a);
            return (
              <li key={a.id}>
                <Link href={`/agents/${a.id}`} className="group block h-full">
                  <Card className="flex h-full flex-col gap-4 transition-[border-color,transform] group-hover:-translate-y-0.5 group-hover:border-primary/50">
                    <div className="flex items-start justify-between gap-3">
                      <AgentAvatar id={a.id} name={a.name} live={state === "answering"} />
                      {state === "answering" ? (
                        <Badge tone="success" dot>
                          Answering calls
                        </Badge>
                      ) : state === "published" ? (
                        <Badge tone="warning">No number yet</Badge>
                      ) : (
                        <Badge>Draft</Badge>
                      )}
                    </div>
                    <div className="min-w-0">
                      <h2 className="truncate font-display text-lg font-semibold">{a.name}</h2>
                      <p className="truncate text-sm text-muted">{templateName(a.template_key) ?? "Custom agent"}</p>
                    </div>
                    <p className="mt-auto text-xs text-muted">
                      Updated {new Date(a.updated_at).toLocaleDateString(undefined, { day: "numeric", month: "short" })}
                    </p>
                  </Card>
                </Link>
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}
