"use client";

import { ArrowLeft, Mic } from "lucide-react";
import Link from "next/link";
import { AgentAvatar } from "@/components/brand/agent-avatar";
import { use, useEffect, useState } from "react";
import { Button, Spinner } from "@/components/ui/button";
import { Alert, Badge, Card, Skeleton, Tabs } from "@/components/ui/card";
import {
  type AgentConfig,
  useAgent,
  useDraft,
  usePublish,
  useRollback,
  useSaveDraft,
  useVersions,
} from "@/features/agents/api";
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
import { useTestRuns } from "@/features/agent-tests/api";
import { TestsPanel } from "@/features/agent-tests/tests-panel";
import { TestCall } from "@/features/agents/test-call";
import { WorkflowsSection } from "@/features/agents/workflows-section";
import { LIVE_LABEL, useLiveState } from "@/features/agents/live";
import { useTemplates } from "@/features/agents/queries";
import { can, useMe } from "@/features/auth/session";
import { ApiError } from "@/lib/api/client";

const TABS = ["Overview", "Settings", "Test call", "Tests"] as const;
type Tab = (typeof TABS)[number];

export default function AgentPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  const agent = useAgent(id);
  const templates = useTemplates();
  const stateOf = useLiveState();
  const [tab, setTab] = useState<Tab>("Overview");

  if (agent.isLoading) return <Skeleton className="h-40" />;
  if (!agent.data) return <Alert>This agent couldn&apos;t be found.</Alert>;
  const a = agent.data;
  const live = Boolean(a.published_version_id);
  const state = stateOf(a);
  const template = templates.data?.find((t) => t.key === a.template_key);

  return (
    <div className="space-y-8">
      <Link href="/agents" className="inline-flex items-center gap-1 text-sm text-muted hover:text-text">
        <ArrowLeft className="size-4" aria-hidden /> All agents
      </Link>
      <Card className="flex flex-wrap items-center gap-5 p-6">
        <AgentAvatar id={a.id} name={a.name} size="lg" live={state === "answering"} />
        <div className="min-w-0 flex-1">
          <h1 className="font-display text-3xl font-semibold tracking-tight break-words">{a.name}</h1>
          <p className="mt-1 flex flex-wrap items-center gap-2 text-sm text-muted">
            <Badge tone={state === "answering" ? "success" : live ? "warning" : "neutral"} dot={state === "answering"}>
              {LIVE_LABEL[state]}
            </Badge>
            <span>{template?.name ?? "Custom agent"}</span>
          </p>
        </div>
        <div className="flex flex-wrap gap-2">
          <Button variant="secondary" onClick={() => setTab("Test call")}>
            <Mic className="size-4" aria-hidden /> Test call
          </Button>
          <Link href={`/agents/${id}/setup?step=0`}>
            <Button>{live ? "Edit with setup guide" : "Continue setup"}</Button>
          </Link>
        </div>
      </Card>
      {state === "published" && (
        <Alert tone="warning">
          Nobody can call this agent yet.{" "}
          <Link href="/phone-numbers" className="font-medium underline">
            Connect a phone number
          </Link>{" "}
          and let this agent answer it. Until then you can talk to it with Test call.
        </Alert>
      )}
      <Tabs tabs={TABS} value={tab} onChange={setTab} label="Agent" />
      <div role="tabpanel">
        {tab === "Overview" && <Versions agentId={id} publishedId={a.published_version_id ?? null} />}
        {tab === "Settings" && <Settings agentId={id} />}
        {tab === "Test call" && <TestCall agentId={id} />}
        {tab === "Tests" && <TestsPanel agentId={id} />}
      </div>
    </div>
  );
}

function Versions({ agentId, publishedId }: { agentId: string; publishedId: string | null }) {
  const { data: me } = useMe();
  const versions = useVersions(agentId);
  const publish = usePublish(agentId);
  const rollback = useRollback(agentId);
  const testRuns = useTestRuns(agentId);
  const [error, setError] = useState<string | null>(null);
  const canPublish = can(me, "agents.publish");
  const publishedNumber = versions.data?.data.find((v) => v.id === publishedId)?.number ?? 0;

  async function run(fn: () => Promise<unknown>) {
    setError(null);
    try {
      await fn();
    } catch (err) {
      setError(err instanceof ApiError ? (err.problem.detail ?? err.problem.title) : "Something went wrong.");
    }
  }

  return (
    <Card className="space-y-4">
      <div>
        <h2 className="font-display text-lg font-semibold">Version history</h2>
        <p className="text-sm text-muted">
          Each saved version is kept. The live version answers calls; calls in progress keep the version they started with.
        </p>
      </div>
      {error && <Alert>{error}</Alert>}
      {versions.data?.data.length ? (
        <ul className="divide-y divide-border">
          {versions.data.data.map((v) => (
            <li key={v.id} className="flex flex-wrap items-center justify-between gap-2 py-3 text-sm">
              <span>
                <span className="font-medium">Version {v.number}</span>{" "}
                {v.id === publishedId && <Badge tone="success">Live</Badge>}{" "}
                <TestBadge run={testRuns.data?.find((r) => r.agent_version_id === v.id)} />
                <span className="block text-muted">
                  {v.change_note || "No note"} · {new Date(v.created_at).toLocaleString()}
                </span>
              </span>
              {canPublish && v.id !== publishedId && (
                <Button
                  variant="secondary"
                  loading={publish.isPending || rollback.isPending}
                  onClick={() =>
                    run(() =>
                      v.number < publishedNumber ? rollback.mutateAsync(v.id) : publish.mutateAsync(v.id),
                    )
                  }
                >
                  {v.number < publishedNumber ? "Roll back to this" : "Make live"}
                </Button>
              )}
            </li>
          ))}
        </ul>
      ) : (
        <p className="text-sm text-muted">No versions yet. Finish the setup guide to publish your first one.</p>
      )}
    </Card>
  );
}

/** The newest test run of a version, so its result is in view when choosing what to make live. */
function TestBadge({ run }: { run?: { status: string; passed: number; total: number } }) {
  if (!run) return null;
  if (run.status === "queued" || run.status === "running") return <Badge>Tests running</Badge>;
  if (run.status === "error") return <Badge tone="warning">Tests couldn&apos;t run</Badge>;
  return (
    <Badge tone={run.passed === run.total ? "success" : "danger"}>
      Tests: {run.passed} of {run.total} passed
    </Badge>
  );
}

function Settings({ agentId }: { agentId: string }) {
  const draft = useDraft(agentId);
  const save = useSaveDraft(agentId);
  const [config, setConfig] = useState<AgentConfig | null>(null);
  const [revision, setRevision] = useState(0);
  const [dirty, setDirty] = useState(false);
  const [advanced, setAdvanced] = useState(false);
  const [message, setMessage] = useState<{ tone: "danger" | "success"; text: string } | null>(null);

  useEffect(() => {
    if (draft.data && !config) {
      setConfig(draft.data.config);
      setRevision(draft.data.revision);
    }
  }, [draft.data, config]);
  if (!config) return <Spinner className="text-muted" />;

  const props: SectionProps = {
    config,
    advanced,
    update: (change) => {
      setConfig((c) => (c ? change(c) : c));
      setDirty(true);
      setMessage(null);
    },
  };

  async function onSave() {
    if (!config) return;
    try {
      const saved = await save.mutateAsync({ revision, config });
      setRevision(saved.revision);
      setDirty(false);
      setMessage({ tone: "success", text: "Saved. Publish a new version to make these changes live." });
    } catch (err) {
      setMessage({
        tone: "danger",
        text: err instanceof ApiError ? (err.problem.errors?.[0]?.message ?? err.problem.detail ?? err.problem.title) : "Couldn't save.",
      });
    }
  }

  const sections: [string, React.ReactNode][] = [
    ["Business", <BusinessSection key="b" {...props} />],
    ["Purpose", <PurposeSection key="p" {...props} />],
    ["Personality", <PersonalitySection key="pe" {...props} />],
    ["Voice", <VoiceSection key="v" {...props} />],
    ["Knowledge", <KnowledgeSection key="k" {...props} />],
    ["Capabilities", <CapabilitiesSection key="c" {...props} />],
    ["Step-by-step flows", <WorkflowsSection key="w" {...props} />],
    ["Business rules", <RulesSection key="r" {...props} />],
    ["Human handoff", <HandoffSection key="h" {...props} />],
  ];

  return (
    <div className="space-y-4">
      <div className="sticky top-2 z-10 flex flex-wrap items-center justify-between gap-3 rounded-xl border border-border bg-surface/95 p-3 shadow-card backdrop-blur">
        <label className="flex items-center gap-2 text-sm">
          <input type="checkbox" checked={advanced} onChange={(e) => setAdvanced(e.target.checked)} />
          Advanced mode
        </label>
        <Button onClick={onSave} disabled={!dirty} loading={save.isPending}>
          Save draft
        </Button>
      </div>
      {message && <Alert tone={message.tone}>{message.text}</Alert>}
      {sections.map(([title, node]) => (
        <Card key={title} className="space-y-4">
          <h2 className="font-display text-lg font-semibold">{title}</h2>
          {node}
        </Card>
      ))}
    </div>
  );
}
