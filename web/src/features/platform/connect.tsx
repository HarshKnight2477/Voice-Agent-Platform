"use client";

import { ExternalLink } from "lucide-react";
import { useState, type FormEvent } from "react";
import { Button } from "@/components/ui/button";
import { Alert, Badge, Card } from "@/components/ui/card";
import { Field, Input } from "@/components/ui/field";
import { problemText } from "@/features/auth/auth-layout";
import { JOB_TEXT, useRefreshPlatform, type Job, type TestResult, type Vendor } from "@/features/platform/api";
import { api, unwrap } from "@/lib/api/client";

const TROUBLE: Record<string, string> = {
  key_refused: "It refused the key during a call. Paste a new one.",
  no_credit: "The account has run out of credit. Add some on its website.",
  too_busy: "It turned requests away because there were too many at once. Ask for a higher limit.",
};

function KeyForm({ vendor, onDone }: { vendor: Vendor; onDone: (saved: boolean) => void }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function save(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const form = new FormData(e.currentTarget);
    setBusy(true);
    setError(null);
    try {
      unwrap(
        await api.PUT("/api/v1/platform/connections/{vendor}", {
          params: { path: { vendor: vendor.id } },
          body: {
            api_key: String(form.get("key") ?? ""),
            base_url: vendor.needs_address ? String(form.get("address") ?? "") : null,
          },
        }),
      );
      onDone(true);
    } catch (err) {
      setError(problemText(err));
      setBusy(false);
    }
  }

  return (
    <form className="space-y-3 border-t border-border pt-4" onSubmit={save} autoComplete="off">
      {error && <Alert>{error}</Alert>}
      {vendor.key_url && (
        <p className="text-sm text-muted">
          1. Open{" "}
          <a
            className="inline-flex items-center gap-1 font-medium text-primary hover:underline"
            href={vendor.key_url}
            target="_blank"
            rel="noreferrer"
          >
            {new URL(vendor.key_url).host} <ExternalLink className="size-3" aria-hidden />
          </a>
          , sign in and create an API key. 2. Paste it here.
        </p>
      )}
      {vendor.needs_address && (
        <Field label="Address" hint="Usually ends in /v1.">
          {(p) => (
            <Input {...p} name="address" placeholder="https://example.com/v1" defaultValue={vendor.connection?.base_url ?? ""} required />
          )}
        </Field>
      )}
      <Field
        label="API key"
        hint={vendor.needs_address ? "Leave empty if it needs none." : "Stored encrypted. It is never shown again."}
      >
        {(p) => (
          <Input {...p} name="key" type="password" autoComplete="off" spellCheck={false} required={!vendor.needs_address} />
        )}
      </Field>
      <div className="flex gap-2">
        <Button type="submit" loading={busy}>
          Check and save
        </Button>
        <Button type="button" variant="ghost" onClick={() => onDone(false)}>
          Cancel
        </Button>
      </div>
    </form>
  );
}

type Step = { job: Job; result: TestResult | { ok: false; message: string } | null };

/** Tests a service in every job it can do, and uses it wherever it passes. */
function UseForAll({ vendor, inUse }: { vendor: Vendor; inUse: Job[] }) {
  const refresh = useRefreshPlatform();
  const [steps, setSteps] = useState<Step[]>([]);
  const [busy, setBusy] = useState(false);
  const jobs = vendor.jobs.filter((j) => j.models.length > 0);
  if (jobs.length === 0 || (jobs.every((j) => inUse.includes(j.job)) && steps.length === 0)) return null;

  async function run() {
    setBusy(true);
    const done: Step[] = [];
    for (const j of jobs) {
      setSteps([...done, { job: j.job, result: null }]);
      let result: Step["result"];
      try {
        result = unwrap(
          await api.PUT("/api/v1/platform/services/{job}", {
            params: { path: { job: j.job } },
            body: { vendor: vendor.id, model: j.models[0].id, voices: [], prices: {} },
          }),
        );
      } catch (err) {
        result = { ok: false, message: problemText(err) };
      }
      done.push({ job: j.job, result });
      setSteps([...done]);
    }
    setBusy(false);
    await refresh();
  }

  return (
    <div className="space-y-2">
      <Button variant="secondary" loading={busy} onClick={run}>
        Test and use for {jobs.map((j) => JOB_TEXT[j.job].verb).join(", ")}
      </Button>
      <ul aria-live="polite" className="space-y-1 text-sm">
        {steps.map(({ job, result }) => (
          <li key={job} className={result && !result.ok ? "text-danger" : "text-muted"}>
            <span className="font-medium">{JOB_TEXT[job].title}:</span>{" "}
            {result ? `${result.ok ? "In use. " : "Not switched. "}${result.message}` : "testing…"}
          </li>
        ))}
      </ul>
    </div>
  );
}

export function VendorCard({ vendor, inUse }: { vendor: Vendor; inUse: Job[] }) {
  const refresh = useRefreshPlatform();
  const [open, setOpen] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const c = vendor.connection;

  async function remove() {
    setError(null);
    try {
      unwrap(await api.DELETE("/api/v1/platform/connections/{vendor}", { params: { path: { vendor: vendor.id } } }));
      await refresh();
    } catch (err) {
      setError(problemText(err));
    }
  }

  return (
    <Card className="space-y-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <h3 className="font-display text-lg font-semibold">{vendor.name}</h3>
          <p className="text-xs text-muted">{vendor.jobs.map((j) => JOB_TEXT[j.job].title).join(" · ")}</p>
        </div>
        {c && (c.trouble ? <Badge tone="danger">Problem</Badge> : <Badge tone="success" dot>Connected</Badge>)}
      </div>
      <p className="text-sm text-muted">{vendor.about}</p>
      {c?.trouble && <Alert tone="warning">{TROUBLE[c.trouble]}</Alert>}
      {c && (
        <p className="text-sm break-words text-muted">
          {c.base_url && <>{c.base_url} · </>}
          {c.key_hint ? <>Key ending in <code>{c.key_hint}</code></> : "Key saved"}
          {inUse.length > 0 && <> · Used for {inUse.map((j) => JOB_TEXT[j].verb).join(", ")}</>}
        </p>
      )}
      {error && <Alert>{error}</Alert>}
      {c && !open && <UseForAll vendor={vendor} inUse={inUse} />}
      {open ? (
        <KeyForm
          vendor={vendor}
          onDone={(saved) => {
            setOpen(false);
            if (saved) void refresh();
          }}
        />
      ) : (
        <div className="flex gap-2">
          <Button variant={c ? "ghost" : "primary"} size={c ? "sm" : "md"} onClick={() => setOpen(true)}>
            {c ? "Replace key" : "Connect"}
            <span className="sr-only"> {vendor.name}</span>
          </Button>
          {c && inUse.length === 0 && (
            <Button variant="ghost" size="sm" onClick={remove}>
              Remove<span className="sr-only"> {vendor.name}</span>
            </Button>
          )}
        </div>
      )}
    </Card>
  );
}
