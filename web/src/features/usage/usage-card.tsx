"use client";

import { useQuery } from "@tanstack/react-query";
import { Card } from "@/components/ui/card";
import { useOrgKey } from "@/features/agents/queries";
import { api, unwrap } from "@/lib/api/client";
import type { components } from "@/lib/api/schema";
import { cn } from "@/lib/cn";

export type Usage = components["schemas"]["CurrentUsage"];

const WARN_AT = 0.8;

export function useUsage() {
  const org = useOrgKey();
  return useQuery({
    queryKey: [org, "usage"],
    queryFn: async () => unwrap(await api.GET("/api/v1/usage/current")),
    refetchInterval: 30_000,
  });
}

/** The day the allowance starts again, in the business's time zone. */
function resetDay(u: Usage): string {
  return new Date(u.resets_at).toLocaleDateString(undefined, { day: "numeric", month: "long", timeZone: u.timezone });
}

const percentUsed = (u: Usage) => Math.round((u.allowance_used ?? 0) * 100);

/** Shown on Home when the month's allowance is nearly or fully used. */
export function AllowanceNotice() {
  const u = useUsage().data;
  if (!u || (u.allowance_used ?? 0) < WARN_AT) return null;
  return (
    <Card role="status" className={cn("text-sm", u.allowance_used_up ? "border-danger" : "border-warning")}>
      <p className="font-medium">
        {u.allowance_used_up ? "This month's allowance is used up" : `You've used ${percentUsed(u)}% of this month's allowance`}
      </p>
      <p className="mt-1 text-muted">
        {u.allowance_used_up
          ? `Outgoing calls, test calls and agent tests are stopped until ${resetDay(u)}. Incoming calls are still answered.`
          : `When it is used up, outgoing calls, test calls and agent tests stop until ${resetDay(u)}. Incoming calls are still answered.`}
      </p>
    </Card>
  );
}

export function UsageCard() {
  const u = useUsage().data;
  if (!u) return null;
  const used = u.allowance_used;
  return (
    <Card>
      <h2 className="font-display text-lg font-semibold">This month</h2>
      <p className="mt-3 text-sm">
        <span className="font-medium tabular-nums">{Math.round(u.minutes_used).toLocaleString()}</span>
        {u.minutes_limit != null && <span className="tabular-nums"> of {u.minutes_limit.toLocaleString()}</span>} call minutes
      </p>
      {used != null && (
        <>
          <div
            role="progressbar"
            aria-label="This month's allowance used"
            aria-valuenow={Math.min(100, percentUsed(u))}
            aria-valuemin={0}
            aria-valuemax={100}
            className="mt-2 h-1.5 overflow-hidden rounded-full bg-surface-2"
          >
            <div
              className={cn("h-full rounded-full", used >= 1 ? "bg-danger" : used >= WARN_AT ? "bg-warning" : "bg-accent")}
              style={{ width: `${Math.min(100, used * 100)}%` }}
            />
          </div>
          <p className="mt-1 text-xs text-muted">
            {percentUsed(u)}% of your allowance used. Starts again on {resetDay(u)}.
          </p>
        </>
      )}
      <p className="mt-4 border-t border-border pt-3 text-sm text-muted">
        <span className="tabular-nums">{u.calls_now}</span> of {u.calls_at_once} lines in use now
      </p>
    </Card>
  );
}
