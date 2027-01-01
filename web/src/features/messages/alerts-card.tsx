"use client";

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Alert, Card } from "@/components/ui/card";
import { useOrgKey } from "@/features/agents/queries";
import { can, useMe } from "@/features/auth/session";
import { useOrganization } from "@/features/calls/api";
import { useMessageSummary } from "@/features/messages/api";
import { api, unwrap } from "@/lib/api/client";

/** Whether owners and admins get an email when a call needs them. */
export function AlertsCard() {
  const org = useOrgKey();
  const { data: me } = useMe();
  const organization = useOrganization();
  const emailWorks = useMessageSummary().data?.email_works;
  const qc = useQueryClient();
  const save = useMutation({
    mutationFn: async (alert_emails: boolean) =>
      unwrap(await api.PATCH("/api/v1/organizations/current", { body: { alert_emails } })),
    onSuccess: () => qc.invalidateQueries({ queryKey: [org, "organization"] }),
  });
  if (!organization.data) return null;
  const on = organization.data.alert_emails;
  return (
    <Card className="space-y-3 p-4 text-sm">
      <label className="flex items-start gap-3">
        <input
          type="checkbox"
          className="mt-1"
          checked={on}
          disabled={!can(me, "org.update") || save.isPending}
          onChange={(e) => save.mutate(e.target.checked)}
        />
        <span>
          <span className="font-medium">Email owners and admins straight away</span>
          <span className="block text-muted">
            For a new message, a caller who describes an emergency, or a transfer nobody answered. The email only links
            here: it never says who called or what they said.
          </span>
        </span>
      </label>
      {on && emailWorks === false && (
        <Alert tone="warning">
          Emails aren&apos;t being sent yet, because this platform has no email service connected. Check this page for
          new messages until then.
        </Alert>
      )}
      {save.isError && <Alert>The change couldn&apos;t be saved. Try again in a moment.</Alert>}
    </Card>
  );
}
