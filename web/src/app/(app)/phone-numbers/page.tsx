"use client";

import { useState, type FormEvent } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Button } from "@/components/ui/button";
import { Phone } from "lucide-react";
import { Alert, Badge, Card, EmptyState, PageHeader, Skeleton } from "@/components/ui/card";
import { Field, Input, Select } from "@/components/ui/field";
import { HowToConnect, LastCall } from "@/features/phone/how-to-connect";
import { usePhoneNumbers } from "@/features/agents/api";
import { useAgents, useOrgKey } from "@/features/agents/queries";
import { can, useMe } from "@/features/auth/session";
import { api, ApiError, unwrap } from "@/lib/api/client";

const PROVIDERS: Record<string, string> = {
  vobiz: "Vobiz",
  plivo: "Plivo",
  exotel: "Exotel",
  twilio: "Twilio",
  telnyx: "Telnyx",
  pbx: "Office phone system (PBX)",
  softphone: "Softphone (for testing)",
  other: "Another provider",
};

function message(err: unknown): string {
  if (err instanceof ApiError) return err.problem.errors?.[0]?.message ?? err.problem.detail ?? err.problem.title;
  return "Something went wrong.";
}

export default function PhoneNumbersPage() {
  const { data: me } = useMe();
  const org = useOrgKey();
  const qc = useQueryClient();
  const numbers = usePhoneNumbers();
  const agents = useAgents();
  const carriers = useQuery({
    queryKey: [org, "carriers"],
    queryFn: async () => unwrap(await api.GET("/api/v1/carriers", { params: { query: { limit: 100 } } })),
  });
  const [error, setError] = useState<string | null>(null);
  const canManage = can(me, "phone_numbers.manage");
  const agentName = (id?: string | null) => agents.data?.data.find((a) => a.id === id)?.name;

  async function run(fn: () => Promise<unknown>) {
    setError(null);
    try {
      await fn();
      await qc.invalidateQueries({ queryKey: [org] });
    } catch (err) {
      setError(message(err));
    }
  }

  async function addCarrier(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const f = new FormData(e.currentTarget);
    const form = e.currentTarget;
    await run(async () => {
      unwrap(
        await api.POST("/api/v1/carriers", {
          body: {
            name: String(f.get("name")),
            provider: String(f.get("provider")) as "other",
            auth_username: String(f.get("username")) || null,
            auth_password: String(f.get("password")) || null,
            outbound_address: String(f.get("outbound")) || null,
          },
        }),
      );
      form.reset();
    });
  }

  async function addNumber(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const f = new FormData(e.currentTarget);
    const form = e.currentTarget;
    await run(async () => {
      unwrap(
        await api.POST("/api/v1/phone-numbers", {
          body: {
            carrier_id: String(f.get("carrier")),
            e164: String(f.get("e164")),
            label: String(f.get("label")),
            agent_id: String(f.get("agent")) || null,
          },
        }),
      );
      form.reset();
    });
  }

  return (
    <div className="space-y-8">
      <PageHeader
        title="Phone numbers"
        description="Keep your phone provider (Vobiz, Plivo, Exotel or your office system) and point your number at an agent."
      />
      {error && <Alert>{error}</Alert>}
      <HowToConnect numbers={(numbers.data?.data ?? []).map((n) => n.e164)} />

      {numbers.isLoading && <Skeleton className="h-24" />}
      {numbers.data?.data.length === 0 && (
        <EmptyState
          icon={<Phone className="size-6" />}
          title="No numbers connected"
          body="Add your phone provider below, then your business number. Until then, test your agents from the browser."
        />
      )}
      {numbers.data?.data.length ? (
        <Card>
          <ul className="divide-y divide-border text-sm">
            {numbers.data.data.map((n) => (
              <li key={n.id} className="flex flex-wrap items-center justify-between gap-2 py-2">
                <span>
                  <span className="font-medium">{n.e164}</span> {n.label && <span className="text-muted">· {n.label}</span>}
                  <span className="block text-muted">
                    <LastCall number={n.e164} />
                    {agentName(n.agent_id) ? `Answered by ${agentName(n.agent_id)}` : "Not answered by any agent"}
                    {n.can_call_out && " · can place calls"}
                  </span>
                </span>
                {n.status === "active" ? <Badge tone="success">Connected</Badge> : n.status === "error" ? <Badge tone="danger">{n.last_error ?? "Error"}</Badge> : <Badge>Connecting</Badge>}
              </li>
            ))}
          </ul>
        </Card>
      ) : null}

      {canManage && (
        <div className="grid gap-4 md:grid-cols-2">
          <Card>
            <form className="space-y-3" onSubmit={addCarrier}>
              <h2 className="font-display text-lg font-semibold">1. Add your phone provider</h2>
              <Field label="Name">{(p) => <Input {...p} name="name" placeholder="Vobiz main line" required />}</Field>
              <Field label="Provider">
                {(p) => (
                  <Select {...p} name="provider" defaultValue="vobiz">
                    {Object.entries(PROVIDERS).map(([key, name]) => (
                      <option key={key} value={key}>
                        {name}
                      </option>
                    ))}
                  </Select>
                )}
              </Field>
              <Field label="Username for incoming calls" hint="Make one up, and enter the same one at your provider.">
                {(p) => <Input {...p} name="username" autoComplete="off" />}
              </Field>
              <Field label="Password for incoming calls" hint="Make up a long one. Stored encrypted and never shown again.">
                {(p) => <Input {...p} name="password" type="password" autoComplete="new-password" />}
              </Field>
              <Field label="Provider's SIP address" hint="Optional. Only if agents should place calls too, e.g. sip.vobiz.ai">
                {(p) => <Input {...p} name="outbound" />}
              </Field>
              <Button type="submit">Add provider</Button>
            </form>
          </Card>
          <Card>
            <form className="space-y-3" onSubmit={addNumber}>
              <h2 className="font-display text-lg font-semibold">2. Add your business number</h2>
              <Field label="Provider">
                {(p) => (
                  <Select {...p} name="carrier" required>
                    {carriers.data?.data.map((c) => (
                      <option key={c.id} value={c.id}>
                        {c.name}
                      </option>
                    ))}
                  </Select>
                )}
              </Field>
              <Field label="Number" hint="International format, e.g. +91 98000 00001">
                {(p) => <Input {...p} name="e164" inputMode="tel" required />}
              </Field>
              <Field label="Label">{(p) => <Input {...p} name="label" placeholder="Reception" />}</Field>
              <Field label="Answered by">
                {(p) => (
                  <Select {...p} name="agent">
                    <option value="">No agent yet</option>
                    {agents.data?.data.map((a) => (
                      <option key={a.id} value={a.id}>
                        {a.name}
                      </option>
                    ))}
                  </Select>
                )}
              </Field>
              <Button type="submit" disabled={!carriers.data?.data.length}>
                Add number
              </Button>
            </form>
          </Card>
        </div>
      )}
    </div>
  );
}
