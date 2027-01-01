"use client";

import { ArrowRight, BookOpen, Bot, CalendarCheck, Check, MessageSquare, Phone, PhoneCall, PhoneIncoming } from "lucide-react";
import Link from "next/link";
import { useQuery } from "@tanstack/react-query";
import { AgentAvatar } from "@/components/brand/agent-avatar";
import { Button } from "@/components/ui/button";
import { Badge, Card, PageHeader, Skeleton, StatCard } from "@/components/ui/card";
import { useKnowledgeBases, usePhoneNumbers } from "@/features/agents/api";
import { LIVE_LABEL, useLiveState } from "@/features/agents/live";
import { useAgents, useOrgKey } from "@/features/agents/queries";
import { percent, useCallAnalytics } from "@/features/analytics/api";
import { useMe } from "@/features/auth/session";
import { useMessageSummary } from "@/features/messages/api";
import { AllowanceNotice, UsageCard } from "@/features/usage/usage-card";
import { api, unwrap } from "@/lib/api/client";
import { cn } from "@/lib/cn";
import { callName } from "@/lib/names";

function greeting(): string {
  const h = new Date().getHours();
  return h < 12 ? "Good morning" : h < 17 ? "Good afternoon" : "Good evening";
}

function useCalls() {
  const org = useOrgKey();
  return useQuery({
    queryKey: [org, "calls", "recent"],
    queryFn: async () => unwrap(await api.GET("/api/v1/calls", { params: { query: { limit: 100 } } })),
    refetchInterval: 15_000,
  });
}

function useBookingsToday() {
  const org = useOrgKey();
  return useQuery({
    queryKey: [org, "bookings", "today"],
    queryFn: async () => {
      const start = new Date();
      start.setHours(0, 0, 0, 0);
      return unwrap(
        await api.GET("/api/v1/bookings", { params: { query: { from: start.toISOString(), days: 1 } } }),
      );
    },
  });
}

const CALL_LABEL: Record<string, string> = { inbound: "Incoming call", outbound: "Outgoing call", test: "Test call" };

export default function HomePage() {
  const { data: me } = useMe();
  const agents = useAgents();
  const calls = useCalls();
  const numbers = usePhoneNumbers();
  const kbs = useKnowledgeBases();
  const bookings = useBookingsToday();
  const stateOf = useLiveState();
  const unread = useMessageSummary().data?.new ?? 0;

  // Today in the business's own time zone, real callers only.
  const today = useCallAnalytics(1).data?.totals;
  const liveAgents = (agents.data?.data ?? []).filter((a) => a.published_version_id);
  const bookingsToday = (bookings.data ?? []).filter((b) => b.status === "confirmed" && b.source !== "block");

  const steps = [
    { done: (agents.data?.data.length ?? 0) > 0, label: "Create your agent", href: "/agents/new" },
    { done: (kbs.data?.data.length ?? 0) > 0, label: "Add your menu, prices or FAQs", href: "/knowledge" },
    { done: (calls.data?.data ?? []).some((c) => c.direction === "test"), label: "Talk to it in a test call", href: "/agents" },
    { done: liveAgents.length > 0, label: "Publish it", href: "/agents" },
    { done: (numbers.data?.data.length ?? 0) > 0, label: "Connect your phone number", href: "/phone-numbers" },
  ];
  const remaining = steps.filter((s) => !s.done).length;
  const firstName = callName(me?.full_name ?? "");
  const answering = (agents.data?.data ?? []).filter((a) => stateOf(a) === "answering");

  return (
    <div className="space-y-8">
      <PageHeader
        eyebrow={new Date().toLocaleDateString(undefined, { weekday: "long", day: "numeric", month: "long" })}
        title={`${greeting()}${firstName ? `, ${firstName}` : ""}`}
        description={
          answering.length
            ? `${answering.length} agent${answering.length > 1 ? "s are" : " is"} answering your calls.`
            : numbers.isLoading
              ? "\u00a0"
              : liveAgents.length
                ? "Your agent is published, but callers can't reach it yet: no phone number is connected."
                : "Your AI receptionist isn't live yet. Finish setting it up below."
        }
        actions={
          <Link href="/agents/new">
            <Button>New agent</Button>
          </Link>
        }
      />

      <AllowanceNotice />
      {unread > 0 && (
        <Link
          href="/messages"
          className="flex items-center gap-3 rounded-xl border border-accent/40 bg-accent-soft px-5 py-4 text-sm hover:brightness-98"
        >
          <MessageSquare className="size-5 text-accent" aria-hidden />
          <span className="flex-1">
            <span className="font-semibold">
              {unread} new message{unread > 1 ? "s" : ""} from callers
            </span>
            <span className="block text-muted">They expect to hear back.</span>
          </span>
          <ArrowRight className="size-4 text-muted" aria-hidden />
        </Link>
      )}

      <section aria-label="Today" className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
        <StatCard
          label="Calls today"
          value={today?.calls ?? "-"}
          hint={today?.conversations ? `${percent(today.success_rate)} success rate` : "No conversations yet"}
          icon={<PhoneIncoming className="size-5" />}
        />
        <StatCard label="Passed to a person" value={today?.transferred ?? "-"} hint="Transferred when callers asked" icon={<PhoneCall className="size-5" />} />
        <StatCard label="Bookings today" value={bookingsToday.length} hint={bookingsToday[0] ? `Next: ${bookingsToday[0].customer_name}` : "No bookings yet"} icon={<CalendarCheck className="size-5" />} />
        <StatCard label="Agents answering calls" value={answering.length} hint={`${agents.data?.data.length ?? 0} in total`} icon={<Bot className="size-5" />} />
      </section>

      <div className="grid gap-6 lg:grid-cols-[minmax(0,1.3fr)_minmax(0,1fr)]">
        <Card className="p-0">
          <div className="flex items-center justify-between px-5 pt-5">
            <h2 className="font-display text-lg font-semibold">Recent calls</h2>
            <Link href="/calls" className="text-sm font-medium text-primary hover:underline">
              See all
            </Link>
          </div>
          {calls.isLoading ? (
            <div className="space-y-2 p-5">
              <Skeleton className="h-12" />
              <Skeleton className="h-12" />
            </div>
          ) : calls.data?.data.length ? (
            <ul className="mt-3 divide-y divide-border">
              {calls.data.data.slice(0, 6).map((c) => (
                <li key={c.id} className="flex items-center justify-between gap-3 px-5 py-3">
                  <span className="flex min-w-0 items-center gap-3">
                    <span className="flex size-9 shrink-0 items-center justify-center rounded-full bg-surface-2 text-muted">
                      <Phone className="size-4" aria-hidden />
                    </span>
                    <span className="min-w-0">
                      <span className="block text-sm font-medium">{CALL_LABEL[c.direction] ?? "Call"}</span>
                      <span className="block truncate text-xs text-muted">
                        {new Date(c.created_at).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" })}
                        {c.duration_seconds != null && ` · ${Math.max(1, Math.round(c.duration_seconds / 60))} min`}
                        {c.intent && ` · ${c.intent}`}
                      </span>
                    </span>
                  </span>
                  <Badge tone={c.status === "completed" ? "success" : c.status === "transferred" ? "primary" : c.status === "failed" ? "danger" : "neutral"}>
                    {c.status.replace("_", " ")}
                  </Badge>
                </li>
              ))}
            </ul>
          ) : (
            <p className="px-5 pt-3 pb-6 text-sm text-muted">No calls yet. Start a test call from any agent.</p>
          )}
        </Card>

        <div className="space-y-6">
          {remaining > 0 && (
            <Card>
              <div className="flex items-baseline justify-between">
                <h2 className="font-display text-lg font-semibold">Get set up</h2>
                <span className="text-sm text-muted">
                  {steps.length - remaining} of {steps.length}
                </span>
              </div>
              <div className="mt-3 h-1.5 overflow-hidden rounded-full bg-surface-2">
                <div
                  className="h-full rounded-full bg-accent transition-all"
                  style={{ width: `${((steps.length - remaining) / steps.length) * 100}%` }}
                />
              </div>
              <ol className="mt-4 space-y-1">
                {steps.map((s) => (
                  <li key={s.label}>
                    <Link
                      href={s.href}
                      className="group flex items-center gap-3 rounded-lg px-2 py-2 text-sm hover:bg-surface-2"
                    >
                      <span
                        className={cn(
                          "flex size-5 items-center justify-center rounded-full border",
                          s.done ? "border-success bg-success text-white" : "border-border",
                        )}
                      >
                        {s.done && <Check className="size-3" aria-hidden />}
                      </span>
                      <span className={cn("flex-1", s.done && "text-muted line-through")}>{s.label}</span>
                      {!s.done && <ArrowRight className="size-4 text-muted opacity-0 group-hover:opacity-100" aria-hidden />}
                    </Link>
                  </li>
                ))}
              </ol>
            </Card>
          )}

          <UsageCard />

          <Card>
            <div className="flex items-center justify-between">
              <h2 className="font-display text-lg font-semibold">Your agents</h2>
              <Link href="/agents" className="text-sm font-medium text-primary hover:underline">
                Manage
              </Link>
            </div>
            {agents.data?.data.length ? (
              <ul className="mt-3 space-y-1">
                {agents.data.data.slice(0, 5).map((a) => (
                  <li key={a.id}>
                    <Link href={`/agents/${a.id}`} className="flex items-center gap-3 rounded-lg px-2 py-2 hover:bg-surface-2">
                      <AgentAvatar id={a.id} name={a.name} size="sm" live={stateOf(a) === "answering"} />
                      <span className="flex-1 truncate text-sm font-medium">{a.name}</span>
                      {stateOf(a) === "answering" ? (
                        <Badge tone="success" dot>
                          {LIVE_LABEL.answering}
                        </Badge>
                      ) : (
                        <Badge tone={a.published_version_id ? "warning" : "neutral"}>
                          {a.published_version_id ? "No number yet" : "Draft"}
                        </Badge>
                      )}
                    </Link>
                  </li>
                ))}
              </ul>
            ) : (
              <p className="mt-3 text-sm text-muted">No agents yet.</p>
            )}
            <p className="mt-4 flex items-center gap-2 border-t border-border pt-3 text-xs text-muted">
              <BookOpen className="size-3.5" aria-hidden /> {kbs.data?.data.length ?? 0} knowledge bases ·{" "}
              <Phone className="size-3.5" aria-hidden /> {numbers.data?.data.length ?? 0} numbers
            </p>
          </Card>
        </div>
      </div>
    </div>
  );
}
