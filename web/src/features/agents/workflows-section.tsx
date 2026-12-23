"use client";

import { ArrowDown, ArrowUp, Plus, Trash2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Badge, Card } from "@/components/ui/card";
import { Field, Input, Select } from "@/components/ui/field";
import type { AgentConfig } from "@/features/agents/api";
import type { SectionProps } from "@/features/agents/sections";

type Workflow = AgentConfig["workflows"][number];
type Step = Workflow["steps"][number];

const KINDS: [Step["kind"], string][] = [
  ["text", "Anything"],
  ["name", "A name"],
  ["phone", "A phone number"],
  ["date", "A date"],
  ["time", "A time"],
  ["number", "A number"],
  ["staff", "Who it's with (from your booking settings)"],
];

const ACTION_LABELS: Record<string, string> = {
  take_message: "Save a message for a callback",
  create_reservation: "Make the reservation",
  book_appointment: "Book the appointment",
  reschedule_appointment: "Move the appointment",
  cancel_appointment: "Cancel the appointment",
};

function slotFrom(question: string, taken: string[]): string {
  const base =
    question
      .toLowerCase()
      .replace(/[^a-z0-9 ]/g, "")
      .split(" ")
      .filter((w) => w.length > 2 && !["what", "your", "would", "like", "should"].includes(w))
      .slice(0, 2)
      .join("_") || "detail";
  let slot = /^[a-z]/.test(base) ? base.slice(0, 30) : `d_${base}`.slice(0, 30);
  let i = 2;
  while (taken.includes(slot)) slot = `${base.slice(0, 27)}_${i++}`;
  return slot;
}

/** Step-by-step flows: the platform asks the questions in order, checks each answer and
 *  only runs the final action after the caller confirms. */
export function WorkflowsSection({ config, update }: SectionProps) {
  const workflows = config.workflows ?? [];
  const setWorkflow = (i: number, change: (w: Workflow) => Workflow) =>
    update((c) => ({ ...c, workflows: c.workflows.map((w, j) => (j === i ? change(w) : w)) }));

  return (
    <div className="space-y-4">
      <p className="text-sm text-muted">
        For tasks that must be done the same way every time, like taking a booking. The agent asks these questions in
        order, checks the answers (a phone number must look like one), reads everything back, and only acts after the
        caller says yes.
      </p>
      {workflows.length === 0 && <p className="text-sm text-muted">No step-by-step flows.</p>}
      {workflows.map((wf, i) => (
        <Card key={wf.key} className="space-y-4 bg-surface-2">
          <div className="flex flex-wrap items-start justify-between gap-2">
            <div>
              <h3 className="font-medium">{wf.name}</h3>
              <p className="text-sm text-muted">Starts when the caller wants: {wf.triggers.join(", ")}</p>
            </div>
            <Button
              type="button"
              variant="ghost"
              aria-label={`Remove ${wf.name}`}
              onClick={() => update((c) => ({ ...c, workflows: c.workflows.filter((_, j) => j !== i) }))}
            >
              <Trash2 className="size-4" />
            </Button>
          </div>
          <ol className="space-y-2">
            {wf.steps.map((step, k) => (
              <li key={step.slot} className="grid items-end gap-2 sm:grid-cols-[auto_1fr_12rem_auto]">
                <span className="pb-2 text-sm text-muted">{k + 1}.</span>
                <Field label="Question">
                  {(p) => (
                    <Input
                      {...p}
                      value={step.question}
                      maxLength={200}
                      onChange={(e) =>
                        setWorkflow(i, (w) => ({
                          ...w,
                          steps: w.steps.map((s, m) => (m === k ? { ...s, question: e.target.value } : s)),
                        }))
                      }
                    />
                  )}
                </Field>
                <Field label="Expect">
                  {(p) => (
                    <Select
                      {...p}
                      value={step.kind}
                      onChange={(e) =>
                        setWorkflow(i, (w) => ({
                          ...w,
                          steps: w.steps.map((s, m) => (m === k ? { ...s, kind: e.target.value as Step["kind"] } : s)),
                        }))
                      }
                    >
                      {KINDS.map(([v, l]) => (
                        <option key={v} value={v}>
                          {l}
                        </option>
                      ))}
                    </Select>
                  )}
                </Field>
                <div className="flex gap-1 pb-0.5">
                  <Button
                    type="button"
                    variant="ghost"
                    aria-label="Move up"
                    disabled={k === 0}
                    onClick={() =>
                      setWorkflow(i, (w) => {
                        const s = [...w.steps];
                        [s[k - 1], s[k]] = [s[k], s[k - 1]];
                        return { ...w, steps: s };
                      })
                    }
                  >
                    <ArrowUp className="size-4" />
                  </Button>
                  <Button
                    type="button"
                    variant="ghost"
                    aria-label="Move down"
                    disabled={k === wf.steps.length - 1}
                    onClick={() =>
                      setWorkflow(i, (w) => {
                        const s = [...w.steps];
                        [s[k + 1], s[k]] = [s[k], s[k + 1]];
                        return { ...w, steps: s };
                      })
                    }
                  >
                    <ArrowDown className="size-4" />
                  </Button>
                  <Button
                    type="button"
                    variant="ghost"
                    aria-label="Remove question"
                    // Details the final action needs can't be removed.
                    disabled={
                      wf.steps.length === 1 ||
                      Object.values(wf.action?.arguments ?? {}).some((v) => v.includes(`{${step.slot}}`))
                    }
                    onClick={() => setWorkflow(i, (w) => ({ ...w, steps: w.steps.filter((_, m) => m !== k) }))}
                  >
                    <Trash2 className="size-4" />
                  </Button>
                </div>
              </li>
            ))}
          </ol>
          <Button
            type="button"
            variant="secondary"
            disabled={wf.steps.length >= 12}
            onClick={() =>
              setWorkflow(i, (w) => ({
                ...w,
                steps: [...w.steps, { slot: slotFrom("extra detail", w.steps.map((s) => s.slot)), question: "Anything else we should know?", kind: "text" }],
              }))
            }
          >
            <Plus className="size-4" /> Add a question
          </Button>
          {wf.action && (
            <p className="text-sm">
              Then: <span className="font-medium">{ACTION_LABELS[wf.action.tool] ?? wf.action.tool}</span>{" "}
              {wf.action.tool !== "take_message" && <Badge tone="warning">Needs a connected system</Badge>}
            </p>
          )}
        </Card>
      ))}
      {!workflows.some((w) => w.key === "callback") && (
        <Button
          type="button"
          variant="secondary"
          onClick={() =>
            update((c) => ({
              ...c,
              workflows: [
                ...c.workflows,
                {
                  key: "callback",
                  name: "Callback request",
                  triggers: ["callback", "message", "call back", "call me"],
                  steps: [
                    { slot: "caller_name", question: "What's your name?", kind: "name" },
                    { slot: "callback_number", question: "What's the best number to reach you?", kind: "phone" },
                    { slot: "topic", question: "What would you like us to call you about?", kind: "text" },
                  ],
                  action: {
                    tool: "take_message",
                    arguments: { caller_name: "{caller_name}", callback_number: "{callback_number}", message: "{topic}" },
                  },
                  done_message: "Thanks, I've passed your message on. Someone will call you back soon.",
                },
              ],
            }))
          }
        >
          <Plus className="size-4" /> Add &ldquo;Callback request&rdquo; flow
        </Button>
      )}
    </div>
  );
}
