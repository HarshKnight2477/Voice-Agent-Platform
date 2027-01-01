"use client";

import { MessageSquare, Phone } from "lucide-react";
import Link from "next/link";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import { Alert, Badge, Card, EmptyState, PageHeader, Skeleton, Tabs } from "@/components/ui/card";
import { can, useMe } from "@/features/auth/session";
import { formatWhen, useOrgTimezone } from "@/features/calls/api";
import { AlertsCard } from "@/features/messages/alerts-card";
import { useCallerMessages, useMarkMessage, type CallerMessage, type MessageStatus } from "@/features/messages/api";

const TABS = ["New", "Done"] as const;
const STATUS: Record<(typeof TABS)[number], MessageStatus> = { New: "new", Done: "done" };

export default function MessagesPage() {
  const { data: me } = useMe();
  const [tab, setTab] = useState<(typeof TABS)[number]>("New");
  const allowed = can(me, "calls.transcript.read");
  return (
    <div className="space-y-6">
      <PageHeader title="Messages" description="What callers asked your agent to pass on. They expect to hear back." />
      {allowed ? (
        <>
          <AlertsCard />
          <Tabs tabs={TABS} value={tab} onChange={setTab} label="Messages" />
          <MessageList status={STATUS[tab]} />
        </>
      ) : (
        <Alert tone="warning">Your role can&apos;t read what callers said. Ask an owner or admin of this business.</Alert>
      )}
    </div>
  );
}

function MessageList({ status }: { status: MessageStatus }) {
  const messages = useCallerMessages(status);
  if (messages.isLoading) return <Skeleton className="h-40" />;
  if (messages.isError) return <Alert>Couldn&apos;t load the messages. Refresh to try again.</Alert>;
  const list = messages.data?.pages.flatMap((p) => p.data) ?? [];
  if (!list.length) {
    return (
      <EmptyState
        icon={<MessageSquare className="size-6" />}
        title={status === "new" ? "No new messages" : "Nothing here yet"}
        body={
          status === "new"
            ? "When your agent takes a message from a caller, it appears here straight away."
            : "Messages you mark as done are kept here."
        }
      />
    );
  }
  return (
    <div className="space-y-3">
      <ul className="space-y-3">
        {list.map((m) => (
          <MessageRow key={m.id} message={m} />
        ))}
      </ul>
      {messages.hasNextPage && (
        <Button variant="secondary" loading={messages.isFetchingNextPage} onClick={() => messages.fetchNextPage()}>
          Show more
        </Button>
      )}
    </div>
  );
}

function MessageRow({ message: m }: { message: CallerMessage }) {
  const { data: me } = useMe();
  const tz = useOrgTimezone();
  const mark = useMarkMessage();
  const next: MessageStatus = m.status === "new" ? "done" : "new";
  return (
    <li>
      <Card className="flex flex-wrap items-start justify-between gap-4 p-4">
        <div className="min-w-0 flex-1 space-y-1.5">
          <p className="flex flex-wrap items-center gap-2 text-sm">
            <span className="text-base font-semibold">{m.caller_name}</span>
            {m.is_test && <Badge>Test call</Badge>}
            <span className="text-xs text-muted">{formatWhen(m.created_at, tz)}</span>
          </p>
          {/* Plain text only: what callers say is never rendered as HTML. */}
          <p className="text-sm whitespace-pre-wrap">{m.message}</p>
          <p className="flex flex-wrap items-center gap-4 text-sm">
            <a className="inline-flex items-center gap-1.5 font-medium text-primary hover:underline" href={`tel:${m.callback_number}`}>
              <Phone className="size-3.5" aria-hidden /> Call {m.callback_number}
            </a>
            <Link className="text-muted hover:underline" href={`/calls/${m.call_id}`}>
              See the call
            </Link>
          </p>
          {mark.isError && <Alert>That couldn&apos;t be saved. Try again in a moment.</Alert>}
        </div>
        {can(me, "agents.write") && (
          <Button
            size="sm"
            variant={next === "done" ? "primary" : "secondary"}
            loading={mark.isPending}
            onClick={() => mark.mutate({ id: m.id, status: next })}
          >
            {next === "done" ? "Done" : "Mark as new"}
          </Button>
        )}
      </Card>
    </li>
  );
}
