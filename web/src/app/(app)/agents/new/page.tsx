"use client";

import {
  Building2,
  Car,
  ConciergeBell,
  HeartPulse,
  Home,
  Scissors,
  ShieldCheck,
  ShoppingBag,
  Smile,
  Utensils,
  Wrench,
  type LucideIcon,
} from "lucide-react";
import { useRouter } from "next/navigation";
import { useState, type FormEvent } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { Button } from "@/components/ui/button";
import { Alert, Card, PageHeader, Skeleton } from "@/components/ui/card";
import { Field, Input } from "@/components/ui/field";
import { useOrgKey, useTemplates } from "@/features/agents/queries";
import { api, ApiError, unwrap } from "@/lib/api/client";
import { cn } from "@/lib/cn";

const ICONS: Record<string, LucideIcon> = {
  general: ConciergeBell,
  restaurant: Utensils,
  dental: Smile,
  healthcare: HeartPulse,
  insurance: ShieldCheck,
  real_estate: Home,
  hotel: Building2,
  salon: Scissors,
  home_services: Wrench,
  automotive: Car,
  retail: ShoppingBag,
};

export default function NewAgentPage() {
  const router = useRouter();
  const templates = useTemplates();
  const qc = useQueryClient();
  const org = useOrgKey();
  const [template, setTemplate] = useState("generic_receptionist");
  const [name, setName] = useState("Receptionist");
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
    <form className="space-y-8 pb-24" onSubmit={create}>
      <PageHeader
        eyebrow="New agent"
        title="What kind of business is it for?"
        description="Pick the closest template. It sets up sensible rules, questions and safety checks for your industry; you can change everything afterwards."
      />
      {error && <Alert>{error}</Alert>}
      <fieldset>
        <legend className="sr-only">Template</legend>
        {templates.isLoading ? (
          <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
            {Array.from({ length: 6 }).map((_, i) => (
              <Skeleton key={i} className="h-28" />
            ))}
          </div>
        ) : (
          <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
            {templates.data?.map((t) => {
              const Icon = ICONS[t.industry] ?? ConciergeBell;
              const selected = template === t.key;
              return (
                <label
                  key={t.key}
                  className={cn(
                    "relative flex cursor-pointer flex-col gap-2 rounded-xl border bg-surface p-4 shadow-card transition-colors",
                    selected ? "border-primary ring-2 ring-primary/25" : "border-border hover:border-primary/40",
                  )}
                >
                  <input
                    type="radio"
                    name="template"
                    value={t.key}
                    checked={selected}
                    onChange={() => {
                      setTemplate(t.key);
                      setName(t.name);
                    }}
                    className="sr-only"
                  />
                  <span
                    className={cn(
                      "flex size-10 items-center justify-center rounded-lg",
                      selected ? "bg-primary text-primary-fg" : "bg-primary-soft text-primary",
                    )}
                  >
                    <Icon className="size-5" aria-hidden />
                  </span>
                  <span className="font-medium">{t.name}</span>
                  <span className="text-sm text-muted">{t.description}</span>
                </label>
              );
            })}
          </div>
        )}
      </fieldset>
      <div className="fixed inset-x-0 bottom-0 z-20 border-t border-border bg-surface/95 backdrop-blur md:left-64">
        <Card className="mx-auto flex max-w-6xl flex-wrap items-end gap-4 rounded-none border-0 bg-transparent px-4 py-4 shadow-none md:px-10">
          <div className="min-w-64 flex-1">
            <Field label="Agent name" hint="Only you see this.">
              {(p) => <Input {...p} value={name} required maxLength={120} onChange={(e) => setName(e.target.value)} />}
            </Field>
          </div>
          <Button type="submit" size="lg" loading={busy}>
            Continue
          </Button>
        </Card>
      </div>
    </form>
  );
}
