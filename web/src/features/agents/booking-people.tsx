"use client";

import { useState } from "react";
import { Button } from "@/components/ui/button";
import { Alert, Skeleton } from "@/components/ui/card";
import { can, useMe } from "@/features/auth/session";
import { problemText, useConnections, useRefreshIntegrations } from "@/features/integrations/api";
import { StaffEditor } from "@/features/integrations/staff-editor";
import { api, unwrap } from "@/lib/api/client";

/** Businesses whose callers book with a person. Word for the people, per template. */
export const PEOPLE: Record<string, string> = {
  dental_receptionist: "dentists",
  healthcare_scheduler: "doctors",
  salon_booking: "stylists",
};

/** Who callers can book with. Shared by all agents of the business, so it is saved on its own. */
export function BookingPeople({ people }: { people: string }) {
  const { data: me } = useMe();
  const connections = useConnections();
  const refresh = useRefreshIntegrations();
  const calendar = connections.data?.find((c) => c.provider === "native_calendar");
  const [edited, setEdited] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  if (!can(me, "integrations.manage")) return null;
  if (connections.isLoading) return <Skeleton className="h-24" />;
  const settings = (calendar?.settings ?? {}) as Record<string, unknown>;
  const saved = JSON.stringify(settings.staff ?? []);

  async function save() {
    if (edited === null) return;
    setBusy(true);
    setError(null);
    try {
      const staff = (JSON.parse(edited) as { name: string }[]).filter((p) => p.name.trim());
      const body = { settings: { ...settings, staff } };
      if (calendar) {
        unwrap(await api.PATCH("/api/v1/integrations/{integration_id}", { params: { path: { integration_id: calendar.id } }, body }));
      } else {
        unwrap(await api.POST("/api/v1/integrations", { body: { provider: "native_calendar", display_name: null, secrets: {}, ...body } }));
      }
      await refresh();
      setEdited(null);
    } catch (err) {
      setError(problemText(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="space-y-3 border-t border-border pt-5">
      <StaffEditor
        title={`Your ${people}`}
        hint={`Callers book with one of them, at a time that is free. Without a list, the agent books one visit at a time and can't say who it's with.`}
        json={edited ?? saved}
        onChange={setEdited}
      />
      {error && <Alert>{error}</Alert>}
      {edited !== null && edited !== saved && (
        <Button type="button" onClick={save} loading={busy}>
          Save {people}
        </Button>
      )}
    </div>
  );
}
