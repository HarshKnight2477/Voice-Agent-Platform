"use client";

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import { Alert, Card } from "@/components/ui/card";
import { Select } from "@/components/ui/field";
import { useOrgKey } from "@/features/agents/queries";
import { can, useMe } from "@/features/auth/session";
import { useOrganization } from "@/features/calls/api";
import { api, unwrap } from "@/lib/api/client";

const CHOICES: Record<number, string> = { 7: "7 days", 30: "30 days", 90: "90 days", 180: "180 days", 365: "1 year", 730: "2 years" };
const label = (days: number) => CHOICES[days] ?? `${days} days`;

/** How long conversations are kept. Owners and admins can change it. */
export function RetentionCard() {
  const org = useOrgKey();
  const { data: me } = useMe();
  const { data } = useOrganization();
  const client = useQueryClient();
  const [chosen, setChosen] = useState<number | null>(null);
  const save = useMutation({
    mutationFn: async (days: number) =>
      unwrap(await api.PATCH("/api/v1/organizations/current", { body: { data_retention_days: days } })),
    onSuccess: async () => {
      await client.invalidateQueries({ queryKey: [org, "organization"] });
      setChosen(null);
    },
  });
  if (!data) return null;
  const now = data.data_retention_days;
  const days = chosen ?? now;
  const options = [...new Set([...Object.keys(CHOICES).map(Number), now])].sort((a, b) => a - b);

  return (
    <Card className="space-y-3 p-4 text-sm">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <p className="max-w-2xl text-muted">
          <span className="font-medium text-text">Kept for {label(now)}.</span> After that, transcripts, recordings,
          messages, past bookings and callers&apos; numbers are deleted. Call times, results and costs stay.
        </p>
        {can(me, "org.update") && (
          <div className="flex items-center gap-2">
            <Select
              aria-label="Keep conversations for"
              className="w-32"
              value={days}
              onChange={(e) => setChosen(Number(e.target.value))}
            >
              {options.map((d) => (
                <option key={d} value={d}>
                  {label(d)}
                </option>
              ))}
            </Select>
            {days !== now && (
              <Button onClick={() => save.mutate(days)} disabled={save.isPending}>
                {save.isPending ? "Saving..." : "Save"}
              </Button>
            )}
          </div>
        )}
      </div>
      {days < now && (
        <Alert tone="warning">
          Conversations older than {label(days)} will be deleted within a day. This can&apos;t be undone.
        </Alert>
      )}
      {save.isError && <Alert>The change couldn&apos;t be saved. Try again in a moment.</Alert>}
    </Card>
  );
}
