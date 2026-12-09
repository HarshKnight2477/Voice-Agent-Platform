"use client";

import { useState } from "react";
import { Button } from "@/components/ui/button";
import { Alert, Badge, Card } from "@/components/ui/card";
import { Field, Input, Select } from "@/components/ui/field";
import { problemText } from "@/features/auth/auth-layout";
import {
  JOB_TEXT,
  PRICES,
  useModelNames,
  useRefreshPlatform,
  type JobState,
  type TestResult,
  type Vendor,
} from "@/features/platform/api";
import { api, unwrap } from "@/lib/api/client";

const OWN = ""; // the server's own models
const TYPED = " "; // a model name that isn't in the list

/** One of the platform's four jobs: which service does it, and trying out another one. */
export function JobCard({
  state,
  vendors,
  result,
  onResult,
}: {
  state: JobState;
  vendors: Vendor[];
  result: TestResult | null;
  onResult: (result: TestResult | null) => void;
}) {
  const { job } = state;
  const text = JOB_TEXT[job];
  const refresh = useRefreshPlatform();
  const able = vendors.filter((v) => v.connection && v.jobs.some((j) => j.job === job));
  const hasOwn = state.own !== "none";

  const [vendorId, setVendorId] = useState(state.vendor ?? (hasOwn ? OWN : (able[0]?.id ?? OWN)));
  const vendor = able.find((v) => v.id === vendorId);
  const offer = vendor?.jobs.find((j) => j.job === job);
  const listed = offer?.models ?? [];
  const first = (v: Vendor | undefined) => v?.jobs.find((j) => j.job === job)?.models[0]?.id ?? TYPED;

  const current = vendor?.id === state.vendor ? state.model : null;
  const [picked, setPicked] = useState(
    current ? (listed.some((m) => m.id === current) ? current : TYPED) : first(vendor),
  );
  const [typed, setTyped] = useState(current && !listed.some((m) => m.id === current) ? current : "");
  const [voices, setVoices] = useState(state.voices.join(", "));
  const [prices, setPrices] = useState<Record<string, string>>(
    Object.fromEntries(Object.entries(state.prices).map(([k, v]) => [k, String(Number(v))])),
  );
  const [busy, setBusy] = useState<"test" | "use" | null>(null);
  const [error, setError] = useState<string | null>(null);

  const isTyped = Boolean(vendor) && picked === TYPED;
  const model = isTyped ? typed.trim() : picked;
  const names = useModelNames(vendorId, isTyped);
  const askVoices = job === "speak" && vendor?.id === "custom";
  const usedNow = state.vendor
    ? `${vendors.find((v) => v.id === state.vendor)?.name ?? state.vendor}, ${state.model}`
    : hasOwn
      ? "This server's own"
      : null;

  function choose(id: string) {
    setVendorId(id);
    setPicked(first(able.find((v) => v.id === id)));
    setTyped("");
    setPrices({});
    onResult(null);
    setError(null);
  }

  async function run(kind: "test" | "use") {
    setBusy(kind);
    onResult(null);
    setError(null);
    const params = { path: { job } };
    try {
      if (!vendor) {
        unwrap(await api.DELETE("/api/v1/platform/services/{job}", { params }));
        await refresh();
        return;
      }
      const body = {
        vendor: vendor.id,
        model,
        voices: askVoices ? voices.split(",").map((v) => v.trim()).filter(Boolean) : [],
        prices: isTyped
          ? Object.fromEntries(PRICES[job].filter((p) => prices[p.key]?.trim()).map((p) => [p.key, prices[p.key].trim()]))
          : {},
      };
      onResult(
        unwrap(
          kind === "test"
            ? await api.POST("/api/v1/platform/services/{job}/test", { params, body })
            : await api.PUT("/api/v1/platform/services/{job}", { params, body }),
        ),
      );
      if (kind === "use") await refresh();
    } catch (err) {
      setError(problemText(err));
    } finally {
      setBusy(null);
    }
  }

  return (
    <Card className="space-y-4">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div>
          <h3 className="font-display text-lg font-semibold">{text.title}</h3>
          <p className="text-sm text-muted">{text.about}</p>
        </div>
        {usedNow ? <Badge tone="success">{usedNow}</Badge> : <Badge tone="warning">Not set up</Badge>}
      </div>

      {able.length === 0 && !hasOwn ? (
        <p className="text-sm text-muted">Connect a service above that does {text.verb}.</p>
      ) : (
        <>
          <div className="grid gap-3 sm:grid-cols-2">
            <Field label="Service">
              {(p) => (
                <Select {...p} value={vendorId} onChange={(e) => choose(e.target.value)}>
                  {hasOwn && <option value={OWN}>This server&apos;s own</option>}
                  {able.map((v) => (
                    <option key={v.id} value={v.id}>
                      {v.name}
                    </option>
                  ))}
                </Select>
              )}
            </Field>
            {vendor && listed.length > 0 && (
              <Field label="Model">
                {(p) => (
                  <Select {...p} value={picked} onChange={(e) => setPicked(e.target.value)}>
                    {listed.map((m) => (
                      <option key={m.id} value={m.id}>
                        {m.note ? `${m.name} (${m.note})` : m.name}
                      </option>
                    ))}
                    {offer?.any_model && <option value={TYPED}>Another model…</option>}
                  </Select>
                )}
              </Field>
            )}
            {isTyped && (
              <Field label="Model name" hint="Exactly as the service writes it.">
                {(p) => (
                  <>
                    <Input {...p} list={`models-${job}`} value={typed} onChange={(e) => setTyped(e.target.value)} />
                    <datalist id={`models-${job}`}>
                      {names.data?.map((n) => <option key={n} value={n} />)}
                    </datalist>
                  </>
                )}
              </Field>
            )}
            {askVoices && (
              <Field label="Voices" hint="Voice names, separated by commas.">
                {(p) => <Input {...p} value={voices} onChange={(e) => setVoices(e.target.value)} />}
              </Field>
            )}
            {isTyped &&
              PRICES[job].map((price) => (
                <Field key={price.key} label={price.label} hint="For spending limits. 0 if it is free.">
                  {(p) => (
                    <Input
                      {...p}
                      inputMode="decimal"
                      value={prices[price.key] ?? ""}
                      onChange={(e) => setPrices((old) => ({ ...old, [price.key]: e.target.value }))}
                    />
                  )}
                </Field>
              ))}
          </div>
          {offer?.limit && <p className="text-sm text-muted">A normal account allows {offer.limit}.</p>}
          {job === "search" && vendorId !== (state.vendor ?? OWN) && (
            <p className="text-sm text-muted">
              Switching reads every document again, which takes a few minutes. Until a document is done, it is only found by
              matching words.
            </p>
          )}
          <div className="flex flex-wrap gap-2 empty:hidden">
            {vendor && (
              <Button variant="secondary" loading={busy === "test"} disabled={busy !== null || !model} onClick={() => run("test")}>
                Test<span className="sr-only"> {text.verb}</span>
              </Button>
            )}
            {(vendor || state.vendor) && (
              <Button loading={busy === "use"} disabled={busy !== null || (Boolean(vendor) && !model)} onClick={() => run("use")}>
                {vendor ? "Test and use" : "Use this server's own"}
                <span className="sr-only"> for {text.verb}</span>
              </Button>
            )}
          </div>
        </>
      )}

      <div aria-live="polite" className="space-y-3 empty:hidden">
        {error && <Alert>{error}</Alert>}
        {result && (
          <Alert tone={result.ok ? "success" : "danger"}>
            <p>
              {result.message}
              {result.switched && " In use from the next call."}
            </p>
            {result.detail && <p className="mt-1 text-xs break-words opacity-80">{result.detail}</p>}
          </Alert>
        )}
        {result?.sound && (
          <audio controls aria-label="Sample of the voice" className="h-10 w-full" src={`data:audio/wav;base64,${result.sound}`} />
        )}
      </div>
    </Card>
  );
}
