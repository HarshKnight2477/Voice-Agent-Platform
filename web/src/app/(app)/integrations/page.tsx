"use client";

import { CalendarDays, Code2, Mail, MessageSquare, Plug, Server, type LucideIcon } from "lucide-react";
import { useSearchParams } from "next/navigation";
import { Suspense, useState, type FormEvent } from "react";
import { Button } from "@/components/ui/button";
import { Alert, Badge, Card, PageHeader, Skeleton } from "@/components/ui/card";
import { Field, Input } from "@/components/ui/field";
import { can, useMe } from "@/features/auth/session";
import {
  problemText,
  useConnections,
  useProviders,
  useRefreshIntegrations,
  type Connection,
  type McpTool,
  type Provider,
} from "@/features/integrations/api";
import { initialValues, SchemaFields, toPayload, type JsonSchema, type Values } from "@/features/integrations/schema-form";
import { api, unwrap } from "@/lib/api/client";

const ICONS: Record<string, LucideIcon> = {
  native_calendar: CalendarDays,
  google_calendar: CalendarDays,
  local_outbox: MessageSquare,
  twilio_sms: MessageSquare,
  smtp_email: Mail,
  custom_api: Code2,
  mcp_server: Server,
};

const GROUPS: [string, string, string[]][] = [
  ["Bookings", "Where reservations and appointments go.", ["scheduling"]],
  ["Confirmations", "How callers get their booking details.", ["sms", "email"]],
  ["Your systems", "Let the agent look things up or act in your own software.", ["custom_tools", "mcp_tools"]],
];

const OAUTH_ERRORS: Record<string, string> = {
  declined: "Google sign-in was cancelled.",
  invalid_state: "That sign-in link expired or wasn't yours. Try again.",
  google_refused: "Google didn't accept the sign-in. Try again.",
};

function StatusBadge({ status }: { status: string }) {
  if (status === "active") return <Badge tone="success" dot>Connected</Badge>;
  if (status === "needs_reauth") return <Badge tone="warning">Sign in again</Badge>;
  if (status === "error") return <Badge tone="danger">Problem</Badge>;
  if (status === "disabled") return <Badge>Paused</Badge>;
  return <Badge>{status}</Badge>;
}

export default function IntegrationsPage() {
  return (
    <Suspense>
      <Integrations />
    </Suspense>
  );
}

function Integrations() {
  const { data: me } = useMe();
  const providers = useProviders();
  const connections = useConnections();
  const params = useSearchParams();
  const canManage = can(me, "integrations.manage");
  const [open, setOpen] = useState<string | null>(null);

  const connected = connections.data ?? [];
  const byKey = new Map((providers.data ?? []).map((p) => [p.key, p]));
  const oauthError = params.get("error");

  if (me && !canManage) {
    return (
      <div className="space-y-8">
        <PageHeader title="Integrations" description="Connect the systems your agents work with." />
        <Alert tone="warning">Only owners and admins can manage integrations.</Alert>
      </div>
    );
  }

  return (
    <div className="space-y-8">
      <PageHeader
        title="Integrations"
        description="Connect your calendar, messaging and your own systems. Agents only use what you switch on, and anything that changes data is read back to the caller first."
      />
      {params.get("connected") === "google_calendar" && <Alert tone="success">Google Calendar is connected.</Alert>}
      {oauthError && <Alert>{OAUTH_ERRORS[oauthError] ?? "Google sign-in didn't work. Try again."}</Alert>}

      {(providers.isLoading || connections.isLoading) && <Skeleton className="h-40" />}
      {(providers.isError || connections.isError) && <Alert>Couldn&apos;t load integrations. Refresh to try again.</Alert>}

      {connected.length > 0 && (
        <section aria-labelledby="connected" className="space-y-3">
          <h2 id="connected" className="font-display text-lg font-semibold">
            Connected
          </h2>
          <div className="grid gap-4 lg:grid-cols-2">
            {connected.map((c) => (
              <ConnectedCard key={c.id} connection={c} provider={byKey.get(c.provider)} />
            ))}
          </div>
        </section>
      )}

      {providers.data &&
        GROUPS.map(([title, blurb, caps]) => {
          const items = providers.data.filter((p) => p.capabilities.some((cap) => caps.includes(cap)));
          return (
            <section key={title} aria-label={title} className="space-y-3">
              <div>
                <h2 className="font-display text-lg font-semibold">{title}</h2>
                <p className="text-sm text-muted">{blurb}</p>
              </div>
              <div className="grid gap-4 lg:grid-cols-2">
                {items.map((p) => {
                  const Icon = ICONS[p.key] ?? Plug;
                  const single = !["custom_api", "mcp_server"].includes(p.key);
                  const already = connected.some((c) => c.provider === p.key);
                  const isOpen = open === p.key;
                  return (
                    <Card key={p.key} className={isOpen ? "lg:col-span-2" : undefined}>
                      <div className="flex items-start gap-4">
                        <span className="flex size-10 shrink-0 items-center justify-center rounded-lg bg-primary/10 text-primary">
                          <Icon className="size-5" aria-hidden />
                        </span>
                        <div className="min-w-0 flex-1">
                          <div className="flex flex-wrap items-center gap-2">
                            <h3 className="font-semibold">{p.name}</h3>
                            {already && <Badge tone="success">Connected</Badge>}
                            {!p.available && <Badge>Coming soon</Badge>}
                          </div>
                          <p className="mt-1 text-sm text-muted">{p.description}</p>
                        </div>
                        {p.available && !(single && already) && !isOpen && (
                          <Button variant="secondary" size="sm" onClick={() => setOpen(p.key)}>
                            Connect
                          </Button>
                        )}
                      </div>
                      {isOpen && (
                        <div className="mt-5 border-t border-border pt-5">
                          {p.key === "google_calendar" ? (
                            <GoogleConnect onCancel={() => setOpen(null)} />
                          ) : p.key === "mcp_server" ? (
                            <McpConnect provider={p} onDone={() => setOpen(null)} />
                          ) : (
                            <ConnectForm provider={p} onDone={() => setOpen(null)} />
                          )}
                        </div>
                      )}
                    </Card>
                  );
                })}
              </div>
            </section>
          );
        })}
    </div>
  );
}

function ConnectedCard({ connection: c, provider }: { connection: Connection; provider?: Provider }) {
  const refresh = useRefreshIntegrations();
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [editing, setEditing] = useState(false);
  const Icon = ICONS[c.provider] ?? Plug;

  async function run(what: string, fn: () => Promise<unknown>) {
    setBusy(what);
    setError(null);
    try {
      await fn();
      await refresh();
    } catch (err) {
      setError(problemText(err));
    } finally {
      setBusy(null);
    }
  }
  const path = { params: { path: { integration_id: c.id } } };
  const editable = provider && Object.keys((provider.settings_schema as JsonSchema).properties ?? {}).length > 0;

  return (
    <Card className={editing ? "lg:col-span-2" : undefined}>
      <div className="flex items-start gap-4">
        <span className="flex size-10 shrink-0 items-center justify-center rounded-lg bg-success/10 text-success">
          <Icon className="size-5" aria-hidden />
        </span>
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-2">
            <h3 className="truncate font-semibold">{c.display_name}</h3>
            <StatusBadge status={c.status} />
          </div>
          <p className="mt-1 text-xs text-muted">
            {[
              provider?.name !== c.display_name ? (provider?.name ?? c.provider) : null,
              c.last_checked_at ? `checked ${new Date(c.last_checked_at).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" })}` : null,
            ]
              .filter(Boolean)
              .join(" · ")}
          </p>
          {c.last_error && <p className="mt-2 text-sm text-danger">{c.last_error}</p>}
          {c.status === "needs_reauth" && (
            <p className="mt-2 text-sm text-muted">Access was removed or expired. Disconnect, then connect Google again.</p>
          )}
        </div>
      </div>
      {error && (
        <div className="mt-3">
          <Alert>{error}</Alert>
        </div>
      )}
      <div className="mt-4 flex flex-wrap gap-2">
        <Button size="sm" variant="secondary" loading={busy === "check"} onClick={() => run("check", async () => unwrap(await api.POST("/api/v1/integrations/{integration_id}/check", path)))}>
          Check connection
        </Button>
        {editable && (
          <Button size="sm" variant="secondary" onClick={() => setEditing((v) => !v)}>
            {editing ? "Close settings" : "Settings"}
          </Button>
        )}
        <Button
          size="sm"
          variant="ghost"
          loading={busy === "pause"}
          onClick={() =>
            run("pause", async () =>
              unwrap(await api.PATCH("/api/v1/integrations/{integration_id}", { ...path, body: { enabled: c.status === "disabled" } })),
            )
          }
        >
          {c.status === "disabled" ? "Resume" : "Pause"}
        </Button>
        <Button
          size="sm"
          variant="ghost"
          className="text-danger"
          loading={busy === "remove"}
          onClick={() => {
            if (window.confirm(`Disconnect ${c.display_name}? Agents stop using it straight away.`)) {
              run("remove", async () => {
                const r = await api.DELETE("/api/v1/integrations/{integration_id}", path);
                if (r.error) unwrap(r);
              });
            }
          }}
        >
          Disconnect
        </Button>
      </div>
      {editing && provider && (
        <SettingsEditor
          schema={provider.settings_schema as JsonSchema}
          saved={c.settings}
          onSave={(settings) =>
            run("save", async () => {
              unwrap(await api.PATCH("/api/v1/integrations/{integration_id}", { ...path, body: { settings } }));
              setEditing(false);
            })
          }
          saving={busy === "save"}
        />
      )}
    </Card>
  );
}

function SettingsEditor({
  schema,
  saved,
  onSave,
  saving,
}: {
  schema: JsonSchema;
  saved: Record<string, unknown>;
  onSave: (settings: Record<string, unknown>) => void;
  saving: boolean;
}) {
  const [values, setValues] = useState<Values>(() => initialValues(schema, saved));
  const [error, setError] = useState<string | null>(null);
  return (
    <form
      className="mt-5 space-y-4 border-t border-border pt-5"
      onSubmit={(e) => {
        e.preventDefault();
        try {
          setError(null);
          onSave(toPayload(schema, values));
        } catch (err) {
          setError((err as Error).message);
        }
      }}
    >
      <div className="grid gap-4 sm:grid-cols-2">
        <SchemaFields schema={schema} values={values} onChange={setValues} />
      </div>
      {error && <Alert>{error}</Alert>}
      <Button type="submit" loading={saving}>
        Save settings
      </Button>
    </form>
  );
}

function ConnectForm({ provider, onDone }: { provider: Provider; onDone: () => void }) {
  const refresh = useRefreshIntegrations();
  const settingsSchema = provider.settings_schema as JsonSchema;
  const secretsSchema = provider.secrets_schema as JsonSchema;
  const [settings, setSettings] = useState<Values>(() => initialValues(settingsSchema));
  const [secrets, setSecrets] = useState<Values>(() => initialValues(secretsSchema));
  const [name, setName] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const hasSecrets = Object.keys(secretsSchema.properties ?? {}).length > 0;

  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      unwrap(
        await api.POST("/api/v1/integrations", {
          body: {
            provider: provider.key,
            display_name: name || null,
            settings: toPayload(settingsSchema, settings),
            secrets: toPayload(secretsSchema, secrets),
          },
        }),
      );
      await refresh();
      onDone();
    } catch (err) {
      setError(err instanceof Error && !("problem" in err) ? err.message : problemText(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <form onSubmit={submit} className="space-y-4">
      {!["native_calendar", "local_outbox"].includes(provider.key) && (
        <Field label="Name (optional)" hint="How it shows on this page.">
          {(p) => <Input {...p} value={name} maxLength={100} onChange={(e) => setName(e.target.value)} />}
        </Field>
      )}
      <div className="grid gap-4 sm:grid-cols-2">
        <SchemaFields schema={settingsSchema} values={settings} onChange={setSettings} />
      </div>
      {hasSecrets && (
        <fieldset className="space-y-4 rounded-lg border border-border p-4">
          <legend className="px-1 text-sm font-medium">Credentials</legend>
          <p className="text-xs text-muted">Stored encrypted. They are never shown again, even to you.</p>
          <div className="grid gap-4 sm:grid-cols-2">
            <SchemaFields schema={secretsSchema} values={secrets} onChange={setSecrets} secret />
          </div>
        </fieldset>
      )}
      {error && <Alert>{error}</Alert>}
      <div className="flex gap-2">
        <Button type="submit" loading={busy}>
          Connect
        </Button>
        <Button type="button" variant="ghost" onClick={onDone}>
          Cancel
        </Button>
      </div>
    </form>
  );
}

function GoogleConnect({ onCancel }: { onCancel: () => void }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  return (
    <div className="space-y-4">
      <p className="text-sm text-muted">
        You&apos;ll sign in with Google and allow two things only: seeing when you&apos;re busy, and adding events for
        bookings the agent makes. We never read your event details.
      </p>
      {error && <Alert tone="warning">{error}</Alert>}
      <div className="flex gap-2">
        <Button
          loading={busy}
          onClick={async () => {
            setBusy(true);
            setError(null);
            try {
              const { authorize_url } = unwrap(await api.POST("/api/v1/integrations/google_calendar/authorize"));
              window.location.assign(authorize_url);
            } catch (err) {
              setError(problemText(err));
              setBusy(false);
            }
          }}
        >
          Sign in with Google
        </Button>
        <Button variant="ghost" onClick={onCancel}>
          Cancel
        </Button>
      </div>
    </div>
  );
}

function McpConnect({ provider, onDone }: { provider: Provider; onDone: () => void }) {
  const refresh = useRefreshIntegrations();
  const [url, setUrl] = useState("");
  const [token, setToken] = useState("");
  const [name, setName] = useState("");
  const [tools, setTools] = useState<McpTool[] | null>(null);
  const [approved, setApproved] = useState<Set<string>>(new Set());
  const [readOnly, setReadOnly] = useState<Set<string>>(new Set());
  const [busy, setBusy] = useState<"find" | "save" | null>(null);
  const [error, setError] = useState<string | null>(null);

  const toggle = (set: Set<string>, name: string, on: boolean) => {
    const next = new Set(set);
    if (on) next.add(name);
    else next.delete(name);
    return next;
  };

  async function find(e: FormEvent) {
    e.preventDefault();
    setBusy("find");
    setError(null);
    try {
      setTools(unwrap(await api.POST("/api/v1/integrations/mcp/discover", { body: { url, bearer_token: token } })));
      setApproved(new Set());
      setReadOnly(new Set());
    } catch (err) {
      setError(problemText(err));
    } finally {
      setBusy(null);
    }
  }

  async function save() {
    setBusy("save");
    setError(null);
    try {
      unwrap(
        await api.POST("/api/v1/integrations", {
          body: {
            provider: provider.key,
            display_name: name || null,
            settings: { url, allowed_tools: [...approved], read_only_tools: [...readOnly].filter((t) => approved.has(t)) },
            secrets: token ? { bearer_token: token } : {},
          },
        }),
      );
      await refresh();
      onDone();
    } catch (err) {
      setError(problemText(err));
    } finally {
      setBusy(null);
    }
  }

  return (
    <div className="space-y-5">
      <form onSubmit={find} className="grid gap-4 sm:grid-cols-[minmax(0,2fr)_minmax(0,1fr)_auto] sm:items-end">
        <Field label="Server address" hint="Must start with https://">
          {(p) => <Input {...p} type="url" required placeholder="https://mcp.example.com/mcp" value={url} onChange={(e) => setUrl(e.target.value)} />}
        </Field>
        <Field label="Access token (optional)">
          {(p) => <Input {...p} type="password" autoComplete="new-password" value={token} onChange={(e) => setToken(e.target.value)} />}
        </Field>
        <Button type="submit" variant="secondary" loading={busy === "find"}>
          Find tools
        </Button>
      </form>
      {error && <Alert>{error}</Alert>}
      {tools && (
        <div className="space-y-3">
          <p className="text-sm text-muted">
            Choose the tools your agents may use. Tools marked <em>look-up only</em> run without asking; everything else is
            read back to the caller for a yes first. Only mark a tool look-up only if it never changes anything.
          </p>
          {tools.length === 0 && <p className="text-sm">This server offers no tools.</p>}
          <ul className="divide-y divide-border rounded-lg border border-border">
            {tools.map((t) => (
              <li key={t.name} className="flex flex-wrap items-start gap-3 p-3 text-sm">
                <input
                  type="checkbox"
                  className="mt-1"
                  aria-label={`Allow ${t.name}`}
                  disabled={!t.usable}
                  checked={approved.has(t.name)}
                  onChange={(e) => setApproved(toggle(approved, t.name, e.target.checked))}
                />
                <span className="min-w-0 flex-1">
                  <span className="font-mono text-xs font-semibold">{t.name}</span>
                  <span className="block text-muted">{t.description || "No description."}</span>
                  {!t.usable && <span className="block text-xs text-danger">Can&apos;t be used: {t.reason}</span>}
                </span>
                {approved.has(t.name) && (
                  <label className="flex items-center gap-2 text-xs">
                    <input type="checkbox" checked={readOnly.has(t.name)} onChange={(e) => setReadOnly(toggle(readOnly, t.name, e.target.checked))} />
                    Look-up only
                  </label>
                )}
              </li>
            ))}
          </ul>
          <Field label="Name (optional)">
            {(p) => <Input {...p} value={name} maxLength={100} onChange={(e) => setName(e.target.value)} />}
          </Field>
          <div className="flex gap-2">
            <Button onClick={save} disabled={approved.size === 0} loading={busy === "save"}>
              Connect with {approved.size} tool{approved.size === 1 ? "" : "s"}
            </Button>
            <Button variant="ghost" onClick={onDone}>
              Cancel
            </Button>
          </div>
        </div>
      )}
    </div>
  );
}
