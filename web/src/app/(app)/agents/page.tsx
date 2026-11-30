"use client";

import { Plus } from "lucide-react";
import Link from "next/link";
import { Button } from "@/components/ui/button";
import { Alert, Badge, Card, EmptyState, Skeleton } from "@/components/ui/card";
import { useAgents } from "@/features/agents/queries";
import { can, useMe } from "@/features/auth/session";

export default function AgentsPage() {
  const { data: me } = useMe();
  const agents = useAgents();
  const canCreate = can(me, "agents.write");

  return (
    <div className="space-y-6">
      <div className="flex items-center justify-between gap-4">
        <div>
          <h1 className="text-2xl font-semibold">Agents</h1>
          <p className="text-sm text-muted">Your AI phone receptionists.</p>
        </div>
        {canCreate && (
          <Link href="/agents/new">
            <Button>
              <Plus className="size-4" aria-hidden /> New agent
            </Button>
          </Link>
        )}
      </div>

      {agents.isLoading && (
        <div className="space-y-3">
          <Skeleton className="h-20" />
          <Skeleton className="h-20" />
        </div>
      )}
      {agents.isError && <Alert>Couldn&apos;t load your agents. Refresh to try again.</Alert>}
      {agents.data && agents.data.data.length === 0 && (
        <EmptyState
          title="No agents yet"
          body="Create an AI receptionist from a template: tell it about your business, pick a voice, test it, then connect a phone number."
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
        <ul className="grid gap-3 sm:grid-cols-2">
          {agents.data.data.map((a) => (
            <li key={a.id}>
              <Link href={`/agents/${a.id}`} className="block">
                <Card className="transition-colors hover:border-primary">
                  <div className="flex items-start justify-between gap-2">
                    <h2 className="font-medium">{a.name}</h2>
                    {a.published_version_id ? <Badge tone="success">Live</Badge> : <Badge>Draft</Badge>}
                  </div>
                  <p className="mt-1 text-sm text-muted">
                    Updated {new Date(a.updated_at).toLocaleDateString()}
                  </p>
                </Card>
              </Link>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
