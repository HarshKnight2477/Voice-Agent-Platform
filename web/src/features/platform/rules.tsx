"use client";

import { useState } from "react";
import { Button } from "@/components/ui/button";
import { Alert, Card } from "@/components/ui/card";
import { Field, Input, Textarea } from "@/components/ui/field";
import { problemText } from "@/features/auth/auth-layout";
import {
  JOB_TEXT,
  useChanges,
  useRefreshPlatform,
  type Job,
  type PlatformSettings,
} from "@/features/platform/api";
import { api, unwrap } from "@/lib/api/client";

const SIGNUP: { value: PlatformSettings["signup"]; title: string; body: string }[] = [
  { value: "closed", title: "Nobody", body: "Only people a business invites to its team can create an account." },
  { value: "listed", title: "People on my list", body: "The addresses below, and people invited to a team." },
  { value: "open", title: "Anyone", body: "Anyone with an email address can start a business here and use your paid services." },
];

/** Who may create an account, and how many calls the whole platform takes at once. */
export function RulesCard({ settings }: { settings: PlatformSettings }) {
  const refresh = useRefreshPlatform();
  const [signup, setSignup] = useState(settings.signup);
  const [list, setList] = useState(settings.signup_allowed.join("\n"));
  const [calls, setCalls] = useState(String(settings.calls_at_once));
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState<{ ok: boolean; text: string } | null>(null);

  async function save() {
    setBusy(true);
    setNote(null);
    try {
      const saved = unwrap(
        await api.PUT("/api/v1/platform/settings", {
          body: { signup, signup_allowed: list.split(/[\s,;]+/).filter(Boolean), calls_at_once: Number(calls) || 0 },
        }),
      );
      setList(saved.signup_allowed.join("\n"));
      setNote({ ok: true, text: "Saved." });
      await refresh();
    } catch (err) {
      setNote({ ok: false, text: problemText(err) });
    } finally {
      setBusy(false);
    }
  }

  return (
    <Card className="space-y-5">
      <fieldset className="space-y-2">
        <legend className="mb-2 text-sm font-medium">Who can create an account?</legend>
        {SIGNUP.map((o) => (
          <label key={o.value} className="flex cursor-pointer gap-3 rounded-lg border border-border p-3 text-sm hover:bg-surface-2">
            <input type="radio" name="signup" className="mt-1" checked={signup === o.value} onChange={() => setSignup(o.value)} />
            <span>
              <span className="block font-medium">{o.title}</span>
              <span className="text-muted">{o.body}</span>
            </span>
          </label>
        ))}
      </fieldset>
      {signup === "open" && (
        <Alert tone="warning">Strangers can then spend your credit, up to each business&apos;s monthly limit.</Alert>
      )}
      {signup === "listed" && (
        <Field label="Allowed addresses" hint="One per line. @example.com allows everyone with an address there.">
          {(p) => <Textarea {...p} value={list} spellCheck={false} onChange={(e) => setList(e.target.value)} />}
        </Field>
      )}
      <Field
        label="Calls at once, all businesses together"
        hint={`0 means no limit. More callers hear that all lines are busy. In progress now: ${settings.calls_now}.`}
      >
        {(p) => <Input {...p} className="max-w-40" type="number" min={0} value={calls} onChange={(e) => setCalls(e.target.value)} />}
      </Field>
      {note && <Alert tone={note.ok ? "success" : "danger"}>{note.text}</Alert>}
      <Button loading={busy} onClick={save}>
        Save
      </Button>
    </Card>
  );
}

type Details = Record<string, unknown>;

/** One line of the change log, in words. */
export function changeText(action: string, d: Details): string {
  const job = JOB_TEXT[d.job as Job]?.title ?? String(d.job);
  switch (action) {
    case "connection.saved":
      return `Saved a key for ${d.vendor}${d.address ? ` (${d.address})` : ""}`;
    case "connection.deleted":
      return `Removed the key for ${d.vendor}`;
    case "service.switched":
      return `${job}: switched to ${d.vendor}, ${d.model}`;
    case "service.own_used":
      return `${job}: back to this server's own`;
    case "settings.saved":
      return `Sign-up: ${d.signup}; calls at once: ${d.calls_at_once || "no limit"}`;
    default:
      return action;
  }
}

export function Changes() {
  const { data } = useChanges();
  if (!data?.length) return null;
  return (
    <section aria-labelledby="changes" className="space-y-3">
      <h2 id="changes" className="font-display text-xl font-semibold">
        Recent changes
      </h2>
      <Card className="p-0">
        <ul className="max-h-80 divide-y divide-border overflow-auto text-sm">
          {data.map((e) => (
            <li key={e.created_at + e.action} className="flex flex-wrap justify-between gap-x-4 gap-y-1 px-4 py-2.5">
              <span className="break-words">{changeText(e.action, e.details)}</span>
              <span className="text-muted">
                {e.actor} · {new Date(e.created_at).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" })}
              </span>
            </li>
          ))}
        </ul>
      </Card>
    </section>
  );
}
