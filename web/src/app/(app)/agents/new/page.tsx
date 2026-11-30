"use client";

import { useRouter } from "next/navigation";
import { useState, type FormEvent } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { Button } from "@/components/ui/button";
import { Alert, Card, Skeleton } from "@/components/ui/card";
import { Field, Input } from "@/components/ui/field";
import { useOrgKey, useTemplates } from "@/features/agents/queries";
import { api, ApiError, unwrap } from "@/lib/api/client";
import { cn } from "@/lib/cn";

export default function NewAgentPage() {
  const router = useRouter();
  const templates = useTemplates();
  const qc = useQueryClient();
  const org = useOrgKey();
  const [template, setTemplate] = useState("generic_receptionist");
  const [name, setName] = useState("Front desk");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function create(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const agent = unwrap(await api.POST("/api/v1/agents", { body: { name, template_key: template } }));
      await qc.invalidateQueries({ queryKey: [org, "agents"] });
      router.push(`/agents/${agent.id}/setup?step=0`);
    } catch (err) {
      setError(err instanceof ApiError ? (err.problem.detail ?? err.problem.title) : "Couldn't create the agent.");
      setBusy(false);
    }
  }

  return (
    <form className="space-y-6" onSubmit={create}>
      <div>
        <h1 className="text-2xl font-semibold">New agent</h1>
        <p className="text-sm text-muted">Start from a template for your kind of business. You can change everything later.</p>
      </div>
      {error && <Alert>{error}</Alert>}
      <fieldset>
        <legend className="mb-3 text-sm font-medium">Template</legend>
        {templates.isLoading ? (
          <div className="grid gap-3 sm:grid-cols-2">
            <Skeleton className="h-24" />
            <Skeleton className="h-24" />
          </div>
        ) : (
          <div className="grid gap-3 sm:grid-cols-2">
            {templates.data?.map((t) => (
              <label
                key={t.key}
                className={cn(
                  "flex cursor-pointer gap-3 rounded-lg border bg-surface p-4",
                  template === t.key ? "border-primary ring-1 ring-primary" : "border-border hover:border-muted",
                )}
              >
                <input
                  type="radio"
                  name="template"
                  value={t.key}
                  checked={template === t.key}
                  onChange={() => {
                    setTemplate(t.key);
                    setName(t.name);
                  }}
                  className="mt-1"
                />
                <span>
                  <span className="block font-medium">{t.name}</span>
                  <span className="text-sm text-muted">{t.description}</span>
                </span>
              </label>
            ))}
          </div>
        )}
      </fieldset>
      <Card className="flex flex-wrap items-end gap-4">
        <div className="min-w-64 flex-1">
          <Field label="Agent name" hint="Only you see this.">
            {(p) => <Input {...p} value={name} required maxLength={120} onChange={(e) => setName(e.target.value)} />}
          </Field>
        </div>
        <Button type="submit" loading={busy}>
          Continue
        </Button>
      </Card>
    </form>
  );
}
