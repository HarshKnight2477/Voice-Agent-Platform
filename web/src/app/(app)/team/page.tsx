"use client";

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { Button } from "@/components/ui/button";
import { Alert, Badge, Card, PageHeader, Skeleton } from "@/components/ui/card";
import { Field, Input, Select } from "@/components/ui/field";
import { useOrgKey } from "@/features/agents/queries";
import { can, useMe } from "@/features/auth/session";
import { problemText } from "@/features/integrations/api";
import { useMessageSummary } from "@/features/messages/api";
import { canManage, GRANTABLE, ROLE_ABOUT, ROLE_LABEL, type Role } from "@/features/team/roles";
import { api, unwrap } from "@/lib/api/client";

export default function TeamPage() {
  const { data: me } = useMe();
  const org = useOrgKey();
  const qc = useQueryClient();
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const emailWorks = useMessageSummary().data?.email_works;
  const readable = can(me, "members.read");
  const members = useQuery({
    queryKey: [org, "team", "members"],
    enabled: readable,
    queryFn: async () =>
      unwrap(await api.GET("/api/v1/organizations/current/members", { params: { query: { limit: 100 } } })),
  });
  const invitations = useQuery({
    queryKey: [org, "team", "invitations"],
    enabled: readable,
    queryFn: async () => unwrap(await api.GET("/api/v1/organizations/current/invitations")),
  });
  const grantable = me?.role ? GRANTABLE[me.role] : [];

  async function run(key: string, fn: () => Promise<unknown>, done?: string) {
    setBusy(key);
    setError(null);
    setNotice(null);
    try {
      await fn();
      await qc.invalidateQueries({ queryKey: [org, "team"] });
      if (done) setNotice(done);
      return true;
    } catch (err) {
      setError(problemText(err));
      return false;
    } finally {
      setBusy(null);
    }
  }

  async function invite(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const form = e.currentTarget;
    const f = new FormData(form);
    const email = String(f.get("email"));
    const sent = await run(
      "invite",
      async () =>
        unwrap(
          await api.POST("/api/v1/organizations/current/invitations", { body: { email, role: String(f.get("role")) as Role } }),
        ),
      emailWorks ? `Invitation sent to ${email}. The link works for 7 days.` : `Invitation made for ${email}.`,
    );
    if (sent) form.reset();
  }

  if (!readable) {
    return (
      <div className="space-y-6">
        <PageHeader title="Team" />
        <Alert tone="warning">Your role can&apos;t see who else works here. Ask an owner or admin.</Alert>
      </div>
    );
  }
  return (
    <div className="space-y-8">
      <PageHeader title="Team" description="Give everybody their own sign-in, with only what they need." />
      {error && <Alert>{error}</Alert>}
      {notice && <Alert tone="success">{notice}</Alert>}

      {can(me, "members.invite") && (
        <Card>
          <form className="grid items-end gap-3 sm:grid-cols-[1fr_14rem_auto]" onSubmit={invite}>
            <Field label="Invite by email">{(p) => <Input {...p} name="email" type="email" required placeholder="name@clinic.com" />}</Field>
            <Field label="Role">
              {(p) => (
                <Select {...p} name="role" defaultValue={grantable.includes("AGENT_MANAGER") ? "AGENT_MANAGER" : grantable[0]}>
                  {grantable.map((r) => (
                    <option key={r} value={r}>
                      {ROLE_LABEL[r]}
                    </option>
                  ))}
                </Select>
              )}
            </Field>
            <Button type="submit" loading={busy === "invite"}>
              Invite
            </Button>
          </form>
          {emailWorks === false && (
            <div className="mt-3">
              <Alert tone="warning">
                This platform has no email service connected yet, so invitations don&apos;t reach people.
              </Alert>
            </div>
          )}
          <dl className="mt-4 grid gap-x-6 gap-y-1 border-t border-border pt-4 text-sm sm:grid-cols-[10rem_1fr]">
            {grantable.map((r) => (
              <div key={r} className="contents">
                <dt className="font-medium">{ROLE_LABEL[r]}</dt>
                <dd className="text-muted">{ROLE_ABOUT[r]}</dd>
              </div>
            ))}
          </dl>
        </Card>
      )}

      <section aria-labelledby="people" className="space-y-2">
        <h2 id="people" className="font-display text-lg font-semibold">
          People
        </h2>
        {members.isLoading && <Skeleton className="h-24" />}
        {members.isError && <Alert>Couldn&apos;t load the team. Refresh to try again.</Alert>}
        {members.data && (
          <Card className="p-0">
            <ul className="divide-y divide-border">
              {members.data.data.map((m) => {
                const self = m.user_id === me?.user_id;
                const canChange = !self && can(me, "members.update_role") && canManage(me?.role, m.role);
                return (
                  <li key={m.user_id} className="flex flex-wrap items-center justify-between gap-3 px-5 py-3 text-sm">
                    <span className="min-w-0">
                      <span className="font-medium">{m.full_name || m.email}</span> {self && <Badge>You</Badge>}
                      <span className="block truncate text-muted">{m.email}</span>
                    </span>
                    <span className="flex items-center gap-2">
                      {canChange ? (
                        <Select
                          aria-label={`Role of ${m.full_name || m.email}`}
                          className="w-40"
                          value={m.role}
                          disabled={busy === m.user_id}
                          onChange={(e) =>
                            run(m.user_id, async () =>
                              unwrap(
                                await api.PATCH("/api/v1/organizations/current/members/{user_id}", {
                                  params: { path: { user_id: m.user_id } },
                                  body: { role: e.target.value as Role },
                                }),
                              ),
                            )
                          }
                        >
                          {grantable.map((r) => (
                            <option key={r} value={r}>
                              {ROLE_LABEL[r]}
                            </option>
                          ))}
                        </Select>
                      ) : (
                        <Badge>{ROLE_LABEL[m.role]}</Badge>
                      )}
                      {!self && can(me, "members.remove") && canManage(me?.role, m.role) && (
                        <Button
                          size="sm"
                          variant="ghost"
                          className="text-danger"
                          loading={busy === m.user_id}
                          onClick={() => {
                            if (!window.confirm(`Remove ${m.full_name || m.email}? They lose access straight away.`)) return;
                            void run(m.user_id, async () => {
                              const r = await api.DELETE("/api/v1/organizations/current/members/{user_id}", {
                                params: { path: { user_id: m.user_id } },
                              });
                              if (r.error) unwrap(r);
                            });
                          }}
                        >
                          Remove
                        </Button>
                      )}
                    </span>
                  </li>
                );
              })}
            </ul>
          </Card>
        )}
      </section>

      {invitations.data && invitations.data.length > 0 && (
        <section aria-labelledby="open" className="space-y-2">
          <h2 id="open" className="font-display text-lg font-semibold">
            Invited, not joined yet
          </h2>
          <Card className="p-0">
            <ul className="divide-y divide-border">
              {invitations.data.map((i) => (
                <li key={i.id} className="flex flex-wrap items-center justify-between gap-3 px-5 py-3 text-sm">
                  <span>
                    <span className="font-medium">{i.email}</span>
                    <span className="block text-muted">
                      {ROLE_LABEL[i.role]} · until {new Date(i.expires_at).toLocaleDateString(undefined, { dateStyle: "medium" })}
                    </span>
                  </span>
                  {can(me, "members.invite") && (
                    <Button
                      size="sm"
                      variant="ghost"
                      loading={busy === i.id}
                      onClick={() =>
                        run(i.id, async () => {
                          const r = await api.DELETE("/api/v1/organizations/current/invitations/{invitation_id}", {
                            params: { path: { invitation_id: i.id } },
                          });
                          if (r.error) unwrap(r);
                        })
                      }
                    >
                      Withdraw
                    </Button>
                  )}
                </li>
              ))}
            </ul>
          </Card>
        </section>
      )}
    </div>
  );
}
