"use client";

import Link from "next/link";
import { use, useEffect, useState } from "react";
import { Button, Spinner } from "@/components/ui/button";
import { Alert, Badge, Card } from "@/components/ui/card";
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
import { TestCall } from "@/features/agents/test-call";
import { WorkflowsSection } from "@/features/agents/workflows-section";
import { can, useMe } from "@/features/auth/session";
import { ApiError } from "@/lib/api/client";
import { cn } from "@/lib/cn";

const TABS = ["Overview", "Settings", "Test"] as const;
type Tab = (typeof TABS)[number];

export default function AgentPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  const agent = useAgent(id);
  const [tab, setTab] = useState<Tab>("Overview");

  if (agent.isLoading) return <Spinner className="size-6 text-muted" />;
  if (!agent.data) return <Alert>This agent couldn&apos;t be found.</Alert>;
  const a = agent.data;

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="text-2xl font-semibold">{a.name}</h1>
          <p className="text-sm text-muted">
            {a.published_version_id ? <Badge tone="success">Live</Badge> : <Badge>Not published</Badge>}
          </p>
        </div>
        <Link href={`/agents/${id}/setup?step=0`}>
          <Button variant="secondary">Open setup guide</Button>
        </Link>
      </div>
      <div role="tablist" aria-label="Agent" className="flex gap-1 border-b border-border">
        {TABS.map((t) => (
          <button
            key={t}
            role="tab"
            aria-selected={tab === t}
            onClick={() => setTab(t)}
            className={cn(
              "-mb-px border-b-2 px-3 py-2 text-sm",
              tab === t ? "border-primary font-medium" : "border-transparent text-muted hover:text-text",
            )}
          >
            {t}
          </button>
        ))}
      </div>
      <div role="tabpanel">
        {tab === "Overview" && <Versions agentId={id} publishedId={a.published_version_id ?? null} />}
        {tab === "Settings" && <Settings agentId={id} />}
        {tab === "Test" && <TestCall agentId={id} />}
      </div>
    </div>
  );
}

function Versions({ agentId, publishedId }: { agentId: string; publishedId: string | null }) {
  const { data: me } = useMe();
  const versions = useVersions(agentId);
  const publish = usePublish(agentId);
  const rollback = useRollback(agentId);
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
        <h2 className="font-medium">Versions</h2>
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
                {v.id === publishedId && <Badge tone="success">Live</Badge>}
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
      <div className="sticky top-0 z-10 flex flex-wrap items-center justify-between gap-3 rounded-lg border border-border bg-surface p-3">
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
          <h2 className="font-medium">{title}</h2>
          {node}
        </Card>
      ))}
    </div>
  );
}
