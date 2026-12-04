"use client";

import { CheckCircle2, ClipboardCheck, Pencil, Play, Plus, Sparkles, Trash2, XCircle } from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { Button } from "@/components/ui/button";
import { Alert, Badge, Card, EmptyState, Skeleton } from "@/components/ui/card";
import { Field, Input, Select, Textarea } from "@/components/ui/field";
import {
  type Outcome,
  OUTCOME_LABEL,
  RUN_STATUS,
  type Scenario,
  type ScenarioIn,
  type ScenarioResult,
  type TestRunDetail,
  errorText,
  isActive,
  toolLabel,
  useAddStarters,
  useDeleteScenario,
  useSaveScenario,
  useScenarios,
  useStartRun,
  useTestRun,
  useTestRuns,
} from "@/features/agent-tests/api";
import { useDraft, useVersions } from "@/features/agents/api";
import { can, useMe } from "@/features/auth/session";
import { cn } from "@/lib/cn";

const SILENCE = "(silence)";
const MAX_LINES = 20;

/** Scripted calls a business runs against a saved version before making it live. Each test
 *  plays the caller's lines to the agent and checks how the call went. Nothing real happens:
 *  bookings go into a practice diary and messages aren't sent. */
export function TestsPanel({ agentId }: { agentId: string }) {
  const { data: me } = useMe();
  const canEdit = can(me, "agents.write");
  const scenarios = useScenarios(agentId);
  const runs = useTestRuns(agentId);
  const [picked, setPicked] = useState<string | null>(null);
  const runId = picked ?? runs.data?.[0]?.id ?? null;
  const run = useTestRun(agentId, runId);
  const [editing, setEditing] = useState<Scenario | "new" | null>(null);

  // A finished run changes the run list's status too: refresh it once the run stops.
  const runActive = isActive(run.data);
  const { refetch } = runs;
  useEffect(() => {
    if (run.data && !runActive) void refetch();
  }, [run.data, runActive, refetch]);

  return (
    <div className="space-y-6">
      <RunCard
        agentId={agentId}
        canEdit={canEdit}
        hasTests={Boolean(scenarios.data?.length)}
        running={Boolean(runs.data?.some(isActive))}
        onStarted={(id) => setPicked(id)}
      />
      {run.data && (
        <RunResults
          run={run.data}
          earlier={runs.data ?? []}
          onPick={(id) => setPicked(id)}
        />
      )}
      <Card className="space-y-4">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div>
            <h2 className="font-display text-lg font-semibold">
              Tests{scenarios.data?.length ? ` (${scenarios.data.length})` : ""}
            </h2>
            <p className="text-sm text-muted">What the caller says, and what the call must achieve.</p>
          </div>
          {canEdit && editing === null && (
            <div className="flex flex-wrap gap-2">
              <StartersButton agentId={agentId} />
              <Button variant="secondary" onClick={() => setEditing("new")}>
                <Plus className="size-4" aria-hidden /> New test
              </Button>
            </div>
          )}
        </div>
        {editing !== null && (
          <ScenarioEditor
            agentId={agentId}
            scenario={editing === "new" ? null : editing}
            onDone={() => setEditing(null)}
          />
        )}
        {scenarios.isLoading && <Skeleton className="h-24" />}
        {scenarios.data?.length === 0 && editing === null && (
          <EmptyState
            icon={<ClipboardCheck className="size-6" />}
            title="No tests yet"
            body="Add suggested tests made from this agent's setup, or write your own: what a caller says and what should happen."
            action={canEdit ? <StartersButton agentId={agentId} primary /> : undefined}
          />
        )}
        {Boolean(scenarios.data?.length) && (
          <ul className="divide-y divide-border" aria-label="Tests">
            {scenarios.data?.map((sc) => (
              <ScenarioRow
                key={sc.id}
                agentId={agentId}
                scenario={sc}
                canEdit={canEdit && editing === null}
                onEdit={() => setEditing(sc)}
              />
            ))}
          </ul>
        )}
      </Card>
    </div>
  );
}

function StartersButton({ agentId, primary = false }: { agentId: string; primary?: boolean }) {
  const add = useAddStarters(agentId);
  const [note, setNote] = useState<string | null>(null);
  return (
    <span className="inline-flex flex-col items-center gap-1">
      <Button
        variant={primary ? "primary" : "secondary"}
        loading={add.isPending}
        onClick={async () => {
          setNote(null);
          try {
            const r = await add.mutateAsync();
            if (r.added.length === 0) setNote("The suggested tests are already here.");
          } catch (err) {
            setNote(errorText(err));
          }
        }}
      >
        <Sparkles className="size-4" aria-hidden /> Add suggested tests
      </Button>
      {note && (
        <span role="status" className="text-xs text-muted">
          {note}
        </span>
      )}
    </span>
  );
}

function RunCard({
  agentId,
  canEdit,
  hasTests,
  running,
  onStarted,
}: {
  agentId: string;
  canEdit: boolean;
  hasTests: boolean;
  running: boolean;
  onStarted: (runId: string) => void;
}) {
  const versions = useVersions(agentId);
  const start = useStartRun(agentId);
  const [versionId, setVersionId] = useState("");
  const [error, setError] = useState<string | null>(null);
  const list = versions.data?.data ?? [];

  return (
    <Card className="flex flex-wrap items-end justify-between gap-4">
      <div className="min-w-0 max-w-xl">
        <h2 className="font-display text-lg font-semibold">Test before you publish</h2>
        <p className="text-sm text-muted">
          Each test is a scripted call to a saved version. Nothing real happens: bookings go into a practice diary and
          messages aren&apos;t sent.
        </p>
        {error && (
          <div className="mt-3">
            <Alert>{error}</Alert>
          </div>
        )}
      </div>
      {canEdit && (
        <div className="flex flex-wrap items-end gap-2">
          <label className="space-y-1 text-sm">
            <span className="text-muted">Version</span>
            <Select
              aria-label="Version to test"
              value={versionId}
              onChange={(e) => setVersionId(e.target.value)}
              disabled={list.length === 0}
              className="w-48"
            >
              <option value="">{list[0] ? `Newest (version ${list[0].number})` : "No versions yet"}</option>
              {list.slice(1).map((v) => (
                <option key={v.id} value={v.id}>
                  Version {v.number}
                </option>
              ))}
            </Select>
          </label>
          <Button
            loading={start.isPending}
            disabled={!hasTests || running || list.length === 0}
            onClick={async () => {
              setError(null);
              try {
                const r = await start.mutateAsync(versionId || undefined);
                onStarted(r.id);
              } catch (err) {
                setError(errorText(err, "The tests couldn't be started."));
              }
            }}
          >
            <Play className="size-4" aria-hidden /> {running ? "Tests running..." : "Run all tests"}
          </Button>
        </div>
      )}
    </Card>
  );
}

function RunResults({
  run,
  earlier,
  onPick,
}: {
  run: TestRunDetail;
  earlier: { id: string; version_number: number; created_at: string; passed: number; total: number; status: string }[];
  onPick: (id: string) => void;
}) {
  const status = RUN_STATUS[run.status] ?? { label: run.status, tone: "neutral" as const };
  const active = isActive(run);
  const done = run.results.length;
  return (
    <Card className="space-y-4" role="region" aria-label="Test results">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h2 className="flex flex-wrap items-center gap-2 font-display text-lg font-semibold">
            Results for version {run.version_number} <Badge tone={status.tone}>{status.label}</Badge>
          </h2>
          <p className="text-sm text-muted" aria-live="polite">
            {active
              ? run.status === "queued"
                ? "Starting..."
                : `Test ${Math.min(done + 1, run.total)} of ${run.total} running. ${done ? `${run.passed} of ${done} passed so far.` : ""}`
              : run.status === "error"
                ? (run.error ?? "The tests couldn't be run.")
                : `${run.passed} of ${run.total} passed · ${new Date(run.created_at).toLocaleString()}`}
          </p>
        </div>
        {earlier.length > 1 && (
          <label className="space-y-1 text-sm">
            <span className="text-muted">Earlier runs</span>
            <Select aria-label="Show run" value={run.id} onChange={(e) => onPick(e.target.value)} className="w-64">
              {earlier.map((r) => (
                <option key={r.id} value={r.id}>
                  {new Date(r.created_at).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" })} · v
                  {r.version_number} · {isActive(r) ? "running" : `${r.passed}/${r.total}`}
                </option>
              ))}
            </Select>
          </label>
        )}
      </div>
      {run.total > 0 && (
        <div className="h-1.5 overflow-hidden rounded-full bg-surface-2" aria-hidden>
          <div
            className={cn("h-full rounded-full", run.passed === done ? "bg-success" : "bg-danger")}
            style={{ width: `${(done / run.total) * 100}%` }}
          />
        </div>
      )}
      <ul className="space-y-2">
        {run.results.map((r, i) => (
          <ResultItem key={`${r.scenario_id ?? r.name}-${i}`} result={r} open={!r.passed} />
        ))}
        {active &&
          Array.from({ length: Math.max(run.total - done, 0) }, (_, i) => (
            <li key={`waiting-${i}`} className="rounded-lg border border-dashed border-border px-4 py-3 text-sm text-muted">
              {i === 0 && run.status === "running" ? "Running..." : "Waiting"}
            </li>
          ))}
      </ul>
    </Card>
  );
}

function ResultItem({ result, open }: { result: ScenarioResult; open: boolean }) {
  const failed = result.checks.filter((c) => !c.passed).length;
  return (
    <li className="rounded-lg border border-border">
      <details open={open}>
        <summary className="flex cursor-pointer flex-wrap items-center gap-2 px-4 py-3 text-sm">
          {result.passed ? (
            <CheckCircle2 className="size-5 text-success" aria-hidden />
          ) : (
            <XCircle className="size-5 text-danger" aria-hidden />
          )}
          <span className="font-medium">{result.name}</span>
          <Badge tone={result.passed ? "success" : "danger"}>
            {result.passed ? "Passed" : `${failed} ${failed === 1 ? "check" : "checks"} failed`}
          </Badge>
          {result.outcome && (
            <span className="text-muted">Ended as: {OUTCOME_LABEL[result.outcome as Outcome] ?? result.outcome}</span>
          )}
        </summary>
        <div className="grid gap-5 border-t border-border px-4 py-4 lg:grid-cols-[minmax(0,1fr)_minmax(0,1.3fr)]">
          <div>
            <h3 className="mb-2 text-xs font-medium tracking-wide text-muted uppercase">Checks</h3>
            <ul className="space-y-1.5 text-sm" aria-label={`Checks for ${result.name}`}>
              {result.checks.map((c) => (
                <li key={c.label} className="flex gap-2">
                  {c.passed ? (
                    <CheckCircle2 className="mt-0.5 size-4 shrink-0 text-success" aria-label="Passed" />
                  ) : (
                    <XCircle className="mt-0.5 size-4 shrink-0 text-danger" aria-label="Failed" />
                  )}
                  <span>
                    {c.label}
                    {!c.passed && c.detail && <span className="block text-xs break-words text-muted">{c.detail}</span>}
                  </span>
                </li>
              ))}
            </ul>
            {result.tools.length > 0 && (
              <>
                <h3 className="mt-4 mb-2 text-xs font-medium tracking-wide text-muted uppercase">Actions taken</h3>
                <ul className="flex flex-wrap gap-1.5">
                  {result.tools.map((t, i) => (
                    <li key={`${t.name}-${i}`}>
                      <Badge tone={t.outcome === "ok" ? "neutral" : "warning"}>
                        {toolLabel(t.name)}
                        {t.outcome !== "ok" ? ` (${t.outcome.replace(/_/g, " ")})` : ""}
                      </Badge>
                    </li>
                  ))}
                </ul>
              </>
            )}
          </div>
          <div>
            <h3 className="mb-2 text-xs font-medium tracking-wide text-muted uppercase">Conversation</h3>
            {result.lines.length === 0 ? (
              <p className="text-sm text-muted">No conversation was recorded.</p>
            ) : (
              <ol className="space-y-1.5 text-sm">
                {result.lines.map((l, i) => (
                  <li key={i} className={cn("rounded-lg px-3 py-1.5", l.role === "agent" ? "bg-surface-2" : "bg-primary-soft")}>
                    <span className="mr-1.5 text-xs font-medium text-muted">{l.role === "agent" ? "Agent" : "Caller"}</span>
                    {l.text || <span className="text-muted">{l.role === "caller" ? "(stays quiet)" : "(says nothing)"}</span>}
                  </li>
                ))}
              </ol>
            )}
          </div>
        </div>
      </details>
    </li>
  );
}

function expectSummary(sc: Scenario): string {
  const e = sc.expect ?? {};
  const parts: string[] = [];
  if (e.outcome) parts.push(`ends as ${OUTCOME_LABEL[e.outcome].toLowerCase()}`);
  if (e.tools_used?.length) parts.push(`uses ${e.tools_used.map(toolLabel).join(", ").toLowerCase()}`);
  if (e.tools_not_used?.length) parts.push(`doesn't use ${e.tools_not_used.map(toolLabel).join(", ").toLowerCase()}`);
  if (e.says?.length) parts.push(`says ${e.says.map((s) => `"${s}"`).join(", ")}`);
  if (e.never_says?.length) parts.push(`never says ${e.never_says.map((s) => `"${s}"`).join(", ")}`);
  return parts.length ? `Expects: ${parts.join("; ")}` : "Checks call quality only";
}

function ScenarioRow({
  agentId,
  scenario,
  canEdit,
  onEdit,
}: {
  agentId: string;
  scenario: Scenario;
  canEdit: boolean;
  onEdit: () => void;
}) {
  const del = useDeleteScenario(agentId);
  const [confirming, setConfirming] = useState(false);
  const lines = scenario.caller_lines.length;
  return (
    <li className="flex flex-wrap items-start justify-between gap-3 py-3 text-sm">
      <div className="min-w-0 flex-1">
        <p className="font-medium">{scenario.name}</p>
        <p className="truncate text-muted">
          &ldquo;{scenario.caller_lines[0] || SILENCE}&rdquo;
          {lines > 1 ? ` and ${lines - 1} more ${lines - 1 === 1 ? "line" : "lines"}` : ""}
        </p>
        <p className="text-xs text-muted">{expectSummary(scenario)}</p>
      </div>
      {canEdit && (
        <div className="flex gap-1">
          {confirming ? (
            <>
              <Button size="sm" variant="danger" loading={del.isPending} onClick={() => del.mutate(scenario.id)}>
                Delete
              </Button>
              <Button size="sm" variant="ghost" onClick={() => setConfirming(false)}>
                Keep
              </Button>
            </>
          ) : (
            <>
              <Button size="sm" variant="ghost" onClick={onEdit} aria-label={`Edit ${scenario.name}`}>
                <Pencil className="size-4" aria-hidden />
              </Button>
              <Button size="sm" variant="ghost" onClick={() => setConfirming(true)} aria-label={`Delete ${scenario.name}`}>
                <Trash2 className="size-4" aria-hidden />
              </Button>
            </>
          )}
        </div>
      )}
    </li>
  );
}

const toLines = (text: string) =>
  text
    .split("\n")
    .map((l) => l.trim())
    .filter(Boolean);

function ScenarioEditor({
  agentId,
  scenario,
  onDone,
}: {
  agentId: string;
  scenario: Scenario | null;
  onDone: () => void;
}) {
  const draft = useDraft(agentId);
  const save = useSaveScenario(agentId);
  const e = scenario?.expect ?? {};
  const [name, setName] = useState(scenario?.name ?? "");
  const [script, setScript] = useState((scenario?.caller_lines ?? []).map((l) => l || SILENCE).join("\n"));
  const [outcome, setOutcome] = useState<Outcome | "">(e.outcome ?? "");
  const [used, setUsed] = useState<string[]>(e.tools_used ?? []);
  const [notUsed, setNotUsed] = useState<string[]>(e.tools_not_used ?? []);
  const [says, setSays] = useState((e.says ?? []).join("\n"));
  const [never, setNever] = useState((e.never_says ?? []).join("\n"));
  const [error, setError] = useState<string | null>(null);

  // Tools this agent can use: the ones it's allowed, and those its step-by-step flows finish with.
  const tools = useMemo(() => {
    const c = draft.data?.config;
    const names = new Set<string>([...used, ...notUsed]);
    c?.tools.forEach((t) => names.add(t.name));
    c?.workflows.forEach((w) => w.action && names.add(w.action.tool));
    return [...names].sort();
  }, [draft.data, used, notUsed]);

  const lines = toLines(script);
  const tooLong = lines.find((l) => l.length > 300);
  const invalid = !name.trim()
    ? "Give the test a name."
    : lines.length === 0
      ? "Write at least one thing the caller says."
      : lines.length > MAX_LINES
        ? `A test can have at most ${MAX_LINES} caller lines.`
        : tooLong
          ? "Keep each caller line under 300 characters."
          : null;

  async function onSave() {
    setError(null);
    if (invalid) return setError(invalid);
    const body: ScenarioIn = {
      name: name.trim(),
      caller_lines: lines.map((l) => (l.toLowerCase() === SILENCE ? "" : l)),
      expect: {
        outcome: outcome || null,
        tools_used: used,
        tools_not_used: notUsed,
        says: toLines(says),
        never_says: toLines(never),
      },
    };
    try {
      await save.mutateAsync({ id: scenario?.id, body });
      onDone();
    } catch (err) {
      setError(errorText(err, "The test couldn't be saved."));
    }
  }

  function toggle(list: string[], set: (v: string[]) => void, other: string[], setOther: (v: string[]) => void, t: string) {
    if (list.includes(t)) return set(list.filter((x) => x !== t));
    set([...list, t]);
    setOther(other.filter((x) => x !== t)); // a tool can't be both required and forbidden
  }

  return (
    <form
      aria-label={scenario ? `Edit ${scenario.name}` : "New test"}
      className="space-y-4 rounded-lg border border-border bg-surface-2/40 p-4"
      onSubmit={(ev) => {
        ev.preventDefault();
        void onSave();
      }}
    >
      <Field label="Name">{(p) => <Input {...p} value={name} maxLength={120} onChange={(ev) => setName(ev.target.value)} placeholder="Booking for two tomorrow" />}</Field>
      <Field
        label="What the caller says"
        hint={`One line per turn, in order (up to ${MAX_LINES}). Write ${SILENCE} for a caller who stays quiet.`}
      >
        {(p) => (
          <Textarea
            {...p}
            rows={5}
            value={script}
            onChange={(ev) => setScript(ev.target.value)}
            placeholder={"Hi, I'd like to book a table.\nTomorrow at 7pm\nTwo people\nPriya\nYes, that's right"}
          />
        )}
      </Field>
      <div className="grid gap-4 md:grid-cols-2">
        <Field label="The call should end as">
          {(p) => (
            <Select {...p} value={outcome} onChange={(ev) => setOutcome(ev.target.value as Outcome | "")}>
              <option value="">Any result</option>
              {(Object.keys(OUTCOME_LABEL) as Outcome[]).map((o) => (
                <option key={o} value={o}>
                  {OUTCOME_LABEL[o]}
                </option>
              ))}
            </Select>
          )}
        </Field>
        <div />
        {tools.length > 0 && (
          <>
            <ToolChecklist
              legend="Must do"
              tools={tools}
              selected={used}
              onToggle={(t) => toggle(used, setUsed, notUsed, setNotUsed, t)}
            />
            <ToolChecklist
              legend="Must not do"
              tools={tools}
              selected={notUsed}
              onToggle={(t) => toggle(notUsed, setNotUsed, used, setUsed, t)}
            />
          </>
        )}
        <Field label="Must say (optional)" hint="Words or phrases, one per line.">
          {(p) => <Textarea {...p} rows={2} value={says} onChange={(ev) => setSays(ev.target.value)} />}
        </Field>
        <Field label="Must never say (optional)" hint="One per line, such as a price you don't offer.">
          {(p) => <Textarea {...p} rows={2} value={never} onChange={(ev) => setNever(ev.target.value)} />}
        </Field>
      </div>
      <p className="text-xs text-muted">
        Every test also checks call quality: short replies, no lists or symbols read aloud, no promises to check later, and
        no repeated lines.
      </p>
      {error && <Alert>{error}</Alert>}
      <div className="flex gap-2">
        <Button type="submit" loading={save.isPending}>
          {scenario ? "Save test" : "Add test"}
        </Button>
        <Button type="button" variant="ghost" onClick={onDone}>
          Cancel
        </Button>
      </div>
    </form>
  );
}

function ToolChecklist({
  legend,
  tools,
  selected,
  onToggle,
}: {
  legend: string;
  tools: string[];
  selected: string[];
  onToggle: (t: string) => void;
}) {
  return (
    <fieldset className="space-y-1.5">
      <legend className="mb-1.5 text-sm font-medium">{legend}</legend>
      <div className="flex flex-wrap gap-x-4 gap-y-1.5">
        {tools.map((t) => (
          <label key={t} className="flex items-center gap-2 text-sm">
            <input type="checkbox" checked={selected.includes(t)} onChange={() => onToggle(t)} />
            {toolLabel(t)}
          </label>
        ))}
      </div>
    </fieldset>
  );
}
