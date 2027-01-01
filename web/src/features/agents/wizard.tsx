"use client";

import { ArrowLeft, ArrowRight, Check } from "lucide-react";
import { useRouter, useSearchParams } from "next/navigation";
import { useEffect, useState, type ReactNode } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { Button, Spinner } from "@/components/ui/button";
import { Alert, Badge, Card } from "@/components/ui/card";
import { Field, Input } from "@/components/ui/field";
import {
  type AgentConfig,
  useAgent,
  useCreateVersion,
  useDraft,
  usePhoneNumbers,
  usePublish,
  useSaveDraft,
} from "@/features/agents/api";
import { BookingPeople, PEOPLE } from "@/features/agents/booking-people";
import { useOrgKey, useTemplates } from "@/features/agents/queries";
import {
  BusinessSection,
  CapabilitiesSection,
  HandoffSection,
  KnowledgeSection,
  PersonalitySection,
  PurposeSection,
  RulesSection,
  VoiceSection,
  type SectionProps,
} from "@/features/agents/sections";
import { AgentAvatar } from "@/components/brand/agent-avatar";
import { TestCall } from "@/features/agents/test-call";
import { WorkflowsSection } from "@/features/agents/workflows-section";
import { api, ApiError, unwrap } from "@/lib/api/client";
import { cn } from "@/lib/cn";

interface Tested {
  versionId: string;
  revision: number;
}

interface Step {
  key: string;
  title: string;
  intro: string;
}

export const STEPS: Step[] = [
  { key: "business", title: "Business", intro: "Tell the agent about your business." },
  { key: "purpose", title: "Purpose", intro: "What the agent is for, and how it answers the phone." },
  { key: "personality", title: "Personality", intro: "How the agent sounds to your callers." },
  { key: "voice", title: "Voice", intro: "Pick a voice. Press play to hear it say your greeting." },
  { key: "knowledge", title: "Knowledge", intro: "Documents the agent can answer from." },
  { key: "capabilities", title: "Capabilities", intro: "What the agent is allowed to do, and tasks it must follow step by step." },
  { key: "rules", title: "Business rules", intro: "Rules the agent always follows." },
  { key: "handoff", title: "Human handoff", intro: "When and where to pass callers to a person." },
  { key: "phone", title: "Phone number", intro: "Which number this agent answers." },
  { key: "test", title: "Test", intro: "Try it before your customers do." },
  { key: "publish", title: "Publish", intro: "Make this version live." },
];

function describe(err: unknown): string {
  if (err instanceof ApiError) {
    const first = err.problem.errors?.[0];
    return first ? `${first.field.replace(/^body\.config\./, "")}: ${first.message}` : err.problem.detail ?? err.problem.title;
  }
  return "Something went wrong. Try again.";
}

export function Wizard({ agentId }: { agentId: string }) {
  const router = useRouter();
  const params = useSearchParams();
  const agent = useAgent(agentId);
  const draft = useDraft(agentId);
  const templates = useTemplates();
  const save = useSaveDraft(agentId);
  const numbers = usePhoneNumbers();
  const [config, setConfig] = useState<AgentConfig | null>(null);
  const [revision, setRevision] = useState(0);
  const [dirty, setDirty] = useState(false);
  const [advanced, setAdvanced] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // The version made for testing, and the draft revision it was made from.
  const [tested, setTested] = useState<Tested | null>(null);
  const step = Math.min(Math.max(Number(params.get("step") ?? 0), 0), STEPS.length - 1);

  useEffect(() => {
    if (draft.data && !config) {
      setConfig(draft.data.config);
      setRevision(draft.data.revision);
    }
  }, [draft.data, config]);

  if (!config || !agent.data) {
    return (
      <div className="flex justify-center p-10">
        {draft.isError ? <Alert>Couldn&apos;t load this agent.</Alert> : <Spinner className="size-6 text-muted" />}
      </div>
    );
  }

  const update: SectionProps["update"] = (change) => {
    setConfig((c) => (c ? change(c) : c));
    setDirty(true);
  };

  async function persist(): Promise<boolean> {
    if (!dirty || !config) return true;
    setError(null);
    try {
      const saved = await save.mutateAsync({ revision, config });
      setRevision(saved.revision);
      setConfig(saved.config);
      setDirty(false);
      return true;
    } catch (err) {
      setError(
        err instanceof ApiError && err.status === 409
          ? "Someone else changed this agent. Reload to see their changes."
          : describe(err),
      );
      return false;
    }
  }

  async function go(to: number) {
    if (await persist()) router.push(`/agents/${agentId}/setup?step=${to}`);
  }

  const template = templates.data?.find((t) => t.key === agent.data.template_key);
  const people = PEOPLE[agent.data.template_key ?? ""];
  const props: SectionProps = { config, update, advanced };
  const openDays = Object.values(config.business.hours ?? {}).filter((ranges) => ranges?.length).length;
  const answers = (numbers.data?.data ?? []).filter((n) => n.agent_id === agentId);
  // Steps that leave the agent unable to do its job when skipped. The others are fine as they are.
  const missing: Partial<Record<string, string>> = {
    ...(openDays === 0 && { business: "Opening hours aren't set: the agent says you're closed every day" }),
    ...(!config.voice.voice_id && { voice: "No voice picked: the agent uses the standard one" }),
    ...(!config.knowledge_base_ids?.length && {
      knowledge: "No documents: it can't answer questions about prices, services or parking",
    }),
    ...(!answers.length && { phone: "No phone number: nobody can call it yet" }),
    ...(!(tested && tested.revision === revision) && { test: "This version hasn't been tried in a test call" }),
  };
  const current = STEPS[step];
  const body: Record<string, ReactNode> = {
    business: (
      <div className="space-y-6">
        <BusinessSection {...props} />
        {people && <BookingPeople people={people} />}
      </div>
    ),
    purpose: <PurposeSection {...props} />,
    personality: <PersonalitySection {...props} />,
    voice: <VoiceSection {...props} />,
    knowledge: <KnowledgeSection {...props} suggestions={template?.suggested_knowledge ?? []} />,
    capabilities: (
      <div className="space-y-8">
        <CapabilitiesSection {...props} />
        <div className="space-y-3 border-t border-border pt-6">
          <h2 className="font-medium">Step-by-step flows</h2>
          <WorkflowsSection {...props} />
        </div>
      </div>
    ),
    rules: <RulesSection {...props} />,
    handoff: <HandoffSection {...props} />,
    phone: <PhoneStep agentId={agentId} />,
    test: (
      <TestStep
        agentId={agentId}
        beforeStart={persist}
        revision={revision}
        tested={tested}
        onTested={setTested}
      />
    ),
    publish: (
      <PublishStep
        missing={STEPS.flatMap((s, i) => (missing[s.key] ? [{ step: i, text: missing[s.key]! }] : []))}
        goTo={go}
        agentId={agentId}
        beforePublish={persist}
        revision={revision}
        tested={tested}
        onDone={() => router.push(`/agents/${agentId}`)}
      />
    ),
  };

  const progress = Math.round((step / (STEPS.length - 1)) * 100);
  return (
    <div className="grid gap-8 xl:grid-cols-[15rem_minmax(0,1fr)]">
      <aside className="min-w-0 xl:sticky xl:top-8 xl:self-start">
        <div className="mb-4 flex items-center gap-3">
          <AgentAvatar id={agent.data.id} name={agent.data.name} size="sm" />
          <span className="min-w-0">
            <span className="block truncate text-sm font-semibold">{agent.data.name}</span>
            <span className="block truncate text-xs text-muted">{template?.name ?? "Custom agent"}</span>
          </span>
        </div>
        <div className="mb-4 h-1.5 overflow-hidden rounded-full bg-surface-2" aria-hidden>
          <div className="h-full rounded-full bg-accent transition-all" style={{ width: `${progress}%` }} />
        </div>
        <nav aria-label="Setup steps">
          <ol className="flex gap-1 overflow-x-auto pb-1 xl:flex-col xl:overflow-visible">
            {STEPS.map((s, i) => (
              <li key={s.key} className="shrink-0">
                <button
                  type="button"
                  onClick={() => go(i)}
                  aria-current={i === step ? "step" : undefined}
                  className={cn(
                    "flex w-full items-center gap-2.5 rounded-lg px-2.5 py-1.5 text-left text-sm transition-colors",
                    i === step ? "bg-primary-soft font-medium text-primary" : "text-muted hover:bg-surface-2 hover:text-text",
                  )}
                >
                  <span
                    className={cn(
                      "flex size-5 shrink-0 items-center justify-center rounded-full text-[11px] font-semibold",
                      i < step && !missing[s.key] && "bg-success text-white",
                      i < step && missing[s.key] && "bg-warning/15 text-warning",
                      i === step && "bg-primary text-primary-fg",
                      i > step && "border border-border",
                    )}
                  >
                    {i >= step ? i + 1 : missing[s.key] ? "!" : <Check className="size-3" aria-hidden />}
                  </span>
                  {s.title}
                  {i < step && missing[s.key] && <span className="sr-only"> (not finished)</span>}
                </button>
              </li>
            ))}
          </ol>
        </nav>
      </aside>

      <div className="min-w-0 space-y-6">
        <div className="flex flex-wrap items-end justify-between gap-3">
          <div>
            <p className="text-xs font-semibold tracking-wider text-accent uppercase">
              Step {step + 1} of {STEPS.length}
            </p>
            <h1 className="font-display text-3xl font-semibold tracking-tight">{current.title}</h1>
            <p className="mt-1 text-sm text-muted">{current.intro}</p>
          </div>
          <label className="flex items-center gap-2 rounded-lg border border-border bg-surface px-3 py-1.5 text-sm">
            <input type="checkbox" checked={advanced} onChange={(e) => setAdvanced(e.target.checked)} />
            Advanced mode
          </label>
        </div>

        {error && <Alert>{error}</Alert>}
        <Card className="p-6">{body[current.key]}</Card>

        <div className="flex items-center justify-between gap-3">
          <Button variant="secondary" onClick={() => go(step - 1)} disabled={step === 0}>
            <ArrowLeft className="size-4" aria-hidden /> Back
          </Button>
          <span className="text-sm text-muted" aria-live="polite">
            {save.isPending ? "Saving…" : dirty ? "Unsaved changes" : "All changes saved"}
          </span>
          {step < STEPS.length - 1 && (
            <Button onClick={() => go(step + 1)} loading={save.isPending}>
              Next <ArrowRight className="size-4" aria-hidden />
            </Button>
          )}
        </div>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------- 9. Phone number

function PhoneStep({ agentId }: { agentId: string }) {
  const numbers = usePhoneNumbers();
  const qc = useQueryClient();
  const org = useOrgKey();
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  async function assign(numberId: string, agent: string | null) {
    setBusy(numberId);
    setError(null);
    try {
      unwrap(
        await api.PATCH("/api/v1/phone-numbers/{number_id}", {
          params: { path: { number_id: numberId } },
          body: { agent_id: agent },
        }),
      );
      await qc.invalidateQueries({ queryKey: [org, "phone-numbers"] });
    } catch (err) {
      setError(describe(err));
    } finally {
      setBusy(null);
    }
  }

  if (numbers.isLoading) return <Spinner className="text-muted" />;
  const list = numbers.data?.data ?? [];
  return (
    <div className="space-y-4">
      {error && <Alert>{error}</Alert>}
      {list.length === 0 ? (
        <Alert tone="warning">
          No phone numbers connected yet. You can skip this: test from the browser now, and connect your business
          number later under Phone numbers.
        </Alert>
      ) : (
        <ul className="space-y-2">
          {list.map((n) => {
            const mine = n.agent_id === agentId;
            return (
              <li key={n.id} className="flex items-center justify-between gap-3 rounded-lg border border-border p-3 text-sm">
                <span>
                  <span className="font-medium">{n.e164}</span> {n.label && <span className="text-muted">· {n.label}</span>}{" "}
                  {mine ? <Badge tone="success">Answered by this agent</Badge> : n.agent_id ? <Badge>Used by another agent</Badge> : null}
                </span>
                <Button
                  variant={mine ? "secondary" : "primary"}
                  loading={busy === n.id}
                  onClick={() => assign(n.id, mine ? null : agentId)}
                >
                  {mine ? "Stop using" : "Use this number"}
                </Button>
              </li>
            );
          })}
        </ul>
      )}
      <p className="text-sm text-muted">Calls reach the agent only after you publish it.</p>
    </div>
  );
}

// ---------------------------------------------------------------- 10. Test

function TestStep({
  agentId,
  beforeStart,
  revision,
  tested,
  onTested,
}: {
  agentId: string;
  beforeStart: () => Promise<boolean>;
  revision: number;
  tested: Tested | null;
  onTested: (t: Tested) => void;
}) {
  const createVersion = useCreateVersion(agentId);
  const [error, setError] = useState<string | null>(null);
  const current = tested && tested.revision === revision ? tested.versionId : null;

  async function prepare() {
    setError(null);
    if (!(await beforeStart())) return;
    try {
      const v = await createVersion.mutateAsync("Test from setup");
      onTested({ versionId: v.id, revision });
    } catch (err) {
      setError(describe(err));
    }
  }

  return (
    <div className="space-y-4">
      <p className="text-sm text-muted">
        Your settings are saved as a test version (not live) so you can talk to it. Try asking about your hours, ask for
        a person, or stay silent for a while.
      </p>
      {error && <Alert>{error}</Alert>}
      {current ? (
        <TestCall agentId={agentId} versionId={current} />
      ) : (
        <Button onClick={prepare} loading={createVersion.isPending}>
          {tested ? "You changed something: prepare a new test" : "Prepare a test"}
        </Button>
      )}
    </div>
  );
}

// ---------------------------------------------------------------- 11. Publish

function PublishStep({
  missing,
  goTo,
  agentId,
  beforePublish,
  revision,
  tested,
  onDone,
}: {
  missing: { step: number; text: string }[];
  goTo: (step: number) => void;
  agentId: string;
  beforePublish: () => Promise<boolean>;
  revision: number;
  tested: Tested | null;
  onDone: () => void;
}) {
  const createVersion = useCreateVersion(agentId);
  const publish = usePublish(agentId);
  const [note, setNote] = useState("First version");
  const [error, setError] = useState<string | null>(null);

  async function run() {
    setError(null);
    if (!(await beforePublish())) return;
    try {
      // Publish exactly what was tested if nothing changed since; otherwise save a new version.
      const versionId =
        tested && tested.revision === revision ? tested.versionId : (await createVersion.mutateAsync(note)).id;
      await publish.mutateAsync(versionId);
      onDone();
    } catch (err) {
      setError(describe(err));
    }
  }

  return (
    <div className="space-y-5">
      {missing.length > 0 && (
        <div className="rounded-xl border border-warning/30 bg-warning/8 p-4 text-sm">
          <p className="font-medium">Worth finishing first</p>
          <ul className="mt-2 space-y-1.5">
            {missing.map((m) => (
              <li key={m.step} className="flex flex-wrap items-center justify-between gap-x-4">
                <span>{m.text}.</span>
                <button type="button" className="font-medium text-primary hover:underline" onClick={() => goTo(m.step)}>
                  Go to {STEPS[m.step]!.title.toLowerCase()}
                </button>
              </li>
            ))}
          </ul>
          <p className="mt-3 text-muted">You can publish anyway and finish these later.</p>
        </div>
      )}
      <div className="rounded-xl bg-primary-soft p-4 text-sm">
        <p className="font-medium text-primary">What happens when you publish</p>
        <ul className="mt-2 list-disc space-y-1 pl-5 text-muted">
          <li>This version starts answering calls to the numbers you assigned.</li>
          <li>Calls already in progress finish on the version they started with.</li>
          <li>You can roll back to any earlier version at any time.</li>
        </ul>
      </div>
      {!(tested && tested.revision === revision) && (
        <Field label="What changed (for your version history)">
          {(p) => <Input {...p} value={note} maxLength={500} onChange={(e) => setNote(e.target.value)} />}
        </Field>
      )}
      {error && <Alert>{error}</Alert>}
      <Button size="lg" onClick={run} loading={createVersion.isPending || publish.isPending}>
        Publish agent
      </Button>
    </div>
  );
}
