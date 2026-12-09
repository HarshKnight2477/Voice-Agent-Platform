"use client";

import { Check, Copy, Download, ExternalLink, ShieldCheck } from "lucide-react";
import { useState, type FormEvent } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Button } from "@/components/ui/button";
import { Alert, Badge, Card, Skeleton } from "@/components/ui/card";
import { Field, Input } from "@/components/ui/field";
import { problemText } from "@/features/auth/auth-layout";
import { meKey } from "@/features/auth/session";
import { api, unwrap } from "@/lib/api/client";

const statusKey = ["two-step"] as const;

function useTwoStep() {
  return useQuery({ queryKey: statusKey, queryFn: async () => unwrap(await api.GET("/api/v1/auth/two-step")) });
}

/** "ABCD EFGH ..." is easier to type into a phone than 32 letters in a row. */
function grouped(key: string) {
  return key.match(/.{1,4}/g)?.join(" ") ?? key;
}

function CopyButton({ text, label }: { text: string; label: string }) {
  const [done, setDone] = useState(false);
  return (
    <Button
      type="button"
      variant="secondary"
      size="sm"
      onClick={async () => {
        await navigator.clipboard.writeText(text);
        setDone(true);
        setTimeout(() => setDone(false), 2000);
      }}
    >
      {done ? <Check className="size-4" aria-hidden /> : <Copy className="size-4" aria-hidden />}
      {done ? "Copied" : label}
    </Button>
  );
}

function BackupCodeList({ codes, onDone }: { codes: string[]; onDone: () => void }) {
  const [saved, setSaved] = useState(false);
  const text = `Backup codes (each works once):\n\n${codes.join("\n")}\n`;
  const file = `data:text/plain;charset=utf-8,${encodeURIComponent(text)}`;
  return (
    <div className="space-y-4">
      <Alert tone="warning">
        Save these backup codes somewhere safe, away from your phone. If you lose your phone, each one lets you sign in
        once. They are shown only now.
      </Alert>
      <ul aria-label="Backup codes" className="grid grid-cols-2 gap-2 rounded-lg bg-surface-2 p-4 font-mono text-sm">
        {codes.map((c) => (
          <li key={c}>{c}</li>
        ))}
      </ul>
      <div className="flex flex-wrap gap-2">
        <CopyButton text={codes.join("\n")} label="Copy codes" />
        <a
          className="inline-flex h-8 items-center gap-2 rounded-lg border border-border bg-surface px-3 text-xs font-medium hover:bg-surface-2"
          href={file}
          download="backup-codes.txt"
        >
          <Download className="size-4" aria-hidden /> Download
        </a>
      </div>
      <label className="flex items-center gap-2 text-sm">
        <input type="checkbox" checked={saved} onChange={(e) => setSaved(e.target.checked)} />
        I have saved my backup codes
      </label>
      <Button disabled={!saved} onClick={onDone}>
        Done
      </Button>
    </div>
  );
}

function CodeInput({ label = "Code from the app" }: { label?: string }) {
  return (
    <Field label={label} hint="Or one of your backup codes.">
      {(p) => <Input {...p} name="code" required autoComplete="one-time-code" maxLength={20} placeholder="123 456" />}
    </Field>
  );
}

/** Off → password → key for the app → first code → backup codes. */
function TurnOn({ onFinished }: { onFinished: () => void }) {
  const [setup, setSetup] = useState<{ key: string; setup_link: string } | null>(null);
  const [codes, setCodes] = useState<string[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function run(e: FormEvent<HTMLFormElement>, work: (form: FormData) => Promise<void>) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await work(new FormData(e.currentTarget));
    } catch (err) {
      setError(problemText(err));
    } finally {
      setBusy(false);
    }
  }

  if (codes) return <BackupCodeList codes={codes} onDone={onFinished} />;

  if (!setup) {
    return (
      <form
        className="space-y-3"
        onSubmit={(e) =>
          run(e, async (form) => {
            setSetup(
              unwrap(
                await api.POST("/api/v1/auth/two-step/start", { body: { password: String(form.get("password") ?? "") } }),
              ),
            );
          })
        }
      >
        {error && <Alert>{error}</Alert>}
        <Field label="Your password" hint="To make sure it's really you.">
          {(p) => <Input {...p} name="password" type="password" autoComplete="current-password" required />}
        </Field>
        <Button type="submit" loading={busy}>
          Continue
        </Button>
      </form>
    );
  }

  return (
    <form
      className="space-y-5"
      onSubmit={(e) =>
        run(e, async (form) => {
          const done = unwrap(
            await api.POST("/api/v1/auth/two-step/on", { body: { code: String(form.get("code") ?? "") } }),
          );
          setCodes(done.backup_codes);
        })
      }
    >
      {error && <Alert>{error}</Alert>}
      <ol className="list-decimal space-y-4 pl-5 text-sm">
        <li>
          Install an authenticator app on your phone if you don&apos;t have one: Google Authenticator, Microsoft
          Authenticator, 1Password or similar.
        </li>
        <li className="space-y-2">
          <p>In the app, add an account and choose to enter a setup key. Type this key, as a time-based key:</p>
          <p className="rounded-lg bg-surface-2 px-4 py-3 font-mono text-base tracking-wider break-all" aria-label="Setup key">
            {grouped(setup.key)}
          </p>
          <div className="flex flex-wrap gap-2">
            <CopyButton text={setup.key} label="Copy key" />
            <a
              className="inline-flex h-8 items-center gap-2 rounded-lg border border-border bg-surface px-3 text-xs font-medium hover:bg-surface-2"
              href={setup.setup_link}
            >
              <ExternalLink className="size-4" aria-hidden /> Open in the app (on this phone)
            </a>
          </div>
        </li>
        <li>Type the 6-digit code the app now shows.</li>
      </ol>
      <Field label="Code from the app">
        {(p) => (
          <Input {...p} name="code" required inputMode="numeric" autoComplete="one-time-code" maxLength={7} placeholder="123 456" />
        )}
      </Field>
      <Button type="submit" loading={busy}>
        Turn on
      </Button>
    </form>
  );
}

function NewCodes({ onClose }: { onClose: () => void }) {
  const [codes, setCodes] = useState<string[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  if (codes) return <BackupCodeList codes={codes} onDone={onClose} />;
  return (
    <form
      className="space-y-3"
      onSubmit={async (e) => {
        e.preventDefault();
        const code = String(new FormData(e.currentTarget).get("code") ?? "");
        setBusy(true);
        setError(null);
        try {
          setCodes(unwrap(await api.POST("/api/v1/auth/two-step/backup-codes", { body: { code } })).backup_codes);
        } catch (err) {
          setError(problemText(err));
        } finally {
          setBusy(false);
        }
      }}
    >
      {error && <Alert>{error}</Alert>}
      <p className="text-sm text-muted">You get 10 new codes. The old ones stop working.</p>
      <CodeInput />
      <div className="flex gap-2">
        <Button type="submit" loading={busy}>
          Make new codes
        </Button>
        <Button type="button" variant="ghost" onClick={onClose}>
          Cancel
        </Button>
      </div>
    </form>
  );
}

function TurnOff({ onClose }: { onClose: (done: boolean) => void }) {
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  return (
    <form
      className="space-y-3"
      onSubmit={async (e) => {
        e.preventDefault();
        const form = new FormData(e.currentTarget);
        setBusy(true);
        setError(null);
        try {
          unwrap(
            await api.POST("/api/v1/auth/two-step/off", {
              body: { password: String(form.get("password") ?? ""), code: String(form.get("code") ?? "") },
            }),
          );
          onClose(true);
        } catch (err) {
          setError(problemText(err));
          setBusy(false);
        }
      }}
    >
      {error && <Alert>{error}</Alert>}
      <p className="text-sm text-muted">Signing in will need only your password again.</p>
      <Field label="Your password">
        {(p) => <Input {...p} name="password" type="password" autoComplete="current-password" required />}
      </Field>
      <CodeInput />
      <div className="flex gap-2">
        <Button type="submit" variant="danger" loading={busy}>
          Turn off
        </Button>
        <Button type="button" variant="ghost" onClick={() => onClose(false)}>
          Cancel
        </Button>
      </div>
    </form>
  );
}

export function TwoStepCard() {
  const qc = useQueryClient();
  const state = useTwoStep();
  const [open, setOpen] = useState<"on" | "codes" | "off" | null>(null);
  const refresh = () => {
    setOpen(null);
    void qc.invalidateQueries({ queryKey: statusKey });
    void qc.invalidateQueries({ queryKey: meKey });
  };

  if (state.isError) return <Alert>Couldn&apos;t load this. Try again in a moment.</Alert>;
  if (!state.data) return <Skeleton className="h-40" />;
  const { on, since, backup_codes_left: left } = state.data;

  return (
    <Card className="space-y-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="flex items-start gap-3">
          <ShieldCheck className="mt-0.5 size-5 text-primary" aria-hidden />
          <div>
            <h2 className="font-display text-lg font-semibold">Two-step sign-in</h2>
            <p className="text-sm text-muted">
              After your password, a code from an app on your phone. Somebody who learns your password still can&apos;t
              get in.
            </p>
          </div>
        </div>
        <Badge tone={on ? "success" : "neutral"} dot>
          {on ? "On" : "Off"}
        </Badge>
      </div>
      {on && open === null && (
        <>
          <p className="text-sm">
            On since {since ? new Date(since).toLocaleDateString() : "today"}. {left} of 10 backup codes left.
          </p>
          {left <= 3 && <Alert tone="warning">Few backup codes left. Make new ones.</Alert>}
          <div className="flex flex-wrap gap-2">
            <Button variant="secondary" onClick={() => setOpen("codes")}>
              New backup codes
            </Button>
            <Button variant="ghost" onClick={() => setOpen("off")}>
              Turn off
            </Button>
          </div>
        </>
      )}
      {!on && open === null && (
        <Button onClick={() => setOpen("on")}>Turn on</Button>
      )}
      {open === "on" && <TurnOn onFinished={refresh} />}
      {open === "codes" && <NewCodes onClose={refresh} />}
      {open === "off" && <TurnOff onClose={(done) => (done ? refresh() : setOpen(null))} />}
    </Card>
  );
}
