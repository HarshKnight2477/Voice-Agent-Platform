"use client";

/**
 * The pieces of an agent's configuration, one section per builder step. The same sections
 * are used by the setup wizard and by the agent's settings page, so both always agree.
 * Plain business language; technical controls appear only in Advanced mode.
 */

import { Pause, Play, X } from "lucide-react";
import { useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { Alert, Badge, Card, Skeleton } from "@/components/ui/card";
import { Field, Input, Select, Textarea } from "@/components/ui/field";
import type { AgentConfig } from "@/features/agents/api";
import { type ToolInfo, useKnowledgeBases, useToolCatalog, useVoices } from "@/features/agents/api";
import { api } from "@/lib/api/client";
import { cn } from "@/lib/cn";

export type Update = (change: (c: AgentConfig) => AgentConfig) => void;

export interface SectionProps {
  config: AgentConfig;
  update: Update;
  advanced: boolean;
}

const DAYS = [
  ["mon", "Monday"],
  ["tue", "Tuesday"],
  ["wed", "Wednesday"],
  ["thu", "Thursday"],
  ["fri", "Friday"],
  ["sat", "Saturday"],
  ["sun", "Sunday"],
] as const;
type Day = (typeof DAYS)[number][0];

const COMMON_TIMEZONES = [
  "Asia/Kolkata",
  "Asia/Dubai",
  "Asia/Singapore",
  "Europe/London",
  "America/New_York",
  "America/Los_Angeles",
  "Australia/Sydney",
  "UTC",
];

function hhmm(v: string | undefined, fallback: string): string {
  return (v ?? fallback).slice(0, 5);
}

// ---------------------------------------------------------------- 1. Business

export function BusinessSection({ config, update }: SectionProps) {
  const b = config.business;
  const setBusiness = (patch: Partial<AgentConfig["business"]>) =>
    update((c) => ({ ...c, business: { ...c.business, ...patch } }));
  const hours = (b.hours ?? {}) as Partial<Record<Day, { open: string; close: string }[]>>;
  const setDay = (day: Day, ranges: { open: string; close: string }[]) =>
    setBusiness({ hours: { ...hours, [day]: ranges } as AgentConfig["business"]["hours"] });

  const openDays = DAYS.filter(([d]) => hours[d]?.length).length;
  const here = Intl.DateTimeFormat().resolvedOptions().timeZone;
  const zone = b.timezone ?? "UTC";
  const applyTo = (days: readonly Day[]) => {
    const first = DAYS.map(([d]) => hours[d]).find((r) => r && r.length) ?? [{ open: "09:00", close: "18:00" }];
    setBusiness({
      hours: Object.fromEntries(days.map((d) => [d, first])) as AgentConfig["business"]["hours"],
    });
  };

  return (
    <div className="space-y-5">
      <div className="grid gap-4 sm:grid-cols-2">
        <Field label="Business name">
          {(p) => <Input {...p} value={b.name} onChange={(e) => setBusiness({ name: e.target.value })} />}
        </Field>
        <Field label="Time zone" hint="Used for opening hours and dates on calls.">
          {(p) => (
            <Select {...p} value={b.timezone ?? "UTC"} onChange={(e) => setBusiness({ timezone: e.target.value })}>
              {[...new Set([zone, here, ...COMMON_TIMEZONES])].map((tz) => (
                <option key={tz}>{tz}</option>
              ))}
            </Select>
          )}
        </Field>
        <Field label="Address" hint="Optional. The agent can tell callers where you are.">
          {(p) => <Input {...p} value={b.address ?? ""} onChange={(e) => setBusiness({ address: e.target.value })} />}
        </Field>
        <Field label="Website" hint="Optional.">
          {(p) => <Input {...p} value={b.website ?? ""} onChange={(e) => setBusiness({ website: e.target.value })} />}
        </Field>
      </div>
      {zone === "UTC" && here !== "UTC" && (
        <Alert tone="warning">
          The time zone is UTC, so the agent&apos;s clock may be hours off yours.{" "}
          <button type="button" className="font-medium underline" onClick={() => setBusiness({ timezone: here })}>
            Use {here}
          </button>
        </Alert>
      )}
      <fieldset className="space-y-2">
        <legend className="text-sm font-medium">Opening hours</legend>
        <div className="flex flex-wrap items-center justify-between gap-2">
          <p className="text-sm text-muted">The agent answers &ldquo;are you open?&rdquo; from these, never by guessing.</p>
          <span className="flex flex-wrap gap-2">
            <Button
              type="button"
              variant="secondary"
              size="sm"
              onClick={() => applyTo(["mon", "tue", "wed", "thu", "fri"])}
            >
              Monday to Friday
            </Button>
            <Button type="button" variant="secondary" size="sm" onClick={() => applyTo(DAYS.map(([d]) => d))}>
              Same hours every day
            </Button>
          </span>
        </div>
        {openDays === 0 && (
          <Alert tone="warning">
            Every day is closed, so the agent tells callers you&apos;re closed and can&apos;t book anything. Set your
            hours below, or start with{" "}
            <button type="button" className="font-medium underline" onClick={() => applyTo(["mon", "tue", "wed", "thu", "fri", "sat"])}>
              Monday to Saturday, 9 am to 6 pm
            </button>
            .
          </Alert>
        )}
        {openDays > 0 && openDays < 3 && (
          <Alert tone="warning">
            Only open {openDays === 1 ? "one day" : "two days"} a week? The agent will turn down bookings on every
            other day.
          </Alert>
        )}
        <div className="divide-y divide-border rounded-lg border border-border">
          {DAYS.map(([day, label]) => {
            const ranges = hours[day] ?? [];
            const open = ranges.length > 0;
            return (
              <div key={day} className="flex flex-wrap items-center gap-3 px-3 py-2">
                <label className="flex w-36 items-center gap-2 text-sm">
                  <input
                    type="checkbox"
                    checked={open}
                    onChange={(e) => setDay(day, e.target.checked ? [{ open: "09:00", close: "18:00" }] : [])}
                  />
                  {label}
                </label>
                {open ? (
                  <div className="flex items-center gap-2 text-sm">
                    <Input
                      type="time"
                      aria-label={`${label} opens`}
                      className="w-32"
                      value={hhmm(ranges[0]?.open, "09:00")}
                      onChange={(e) => setDay(day, [{ ...ranges[0], open: e.target.value }, ...ranges.slice(1)])}
                    />
                    <span className="text-muted">to</span>
                    <Input
                      type="time"
                      aria-label={`${label} closes`}
                      className="w-32"
                      value={hhmm(ranges[0]?.close, "18:00")}
                      onChange={(e) => setDay(day, [{ ...ranges[0], close: e.target.value }, ...ranges.slice(1)])}
                    />
                    {ranges.length > 1 && <Badge>+ second shift</Badge>}
                  </div>
                ) : (
                  <span className="text-sm text-muted">Closed</span>
                )}
              </div>
            );
          })}
        </div>
      </fieldset>
    </div>
  );
}

// ---------------------------------------------------------------- 2. Purpose

const TIERS = [
  ["fast", "Fastest replies"],
  ["balanced", "Balanced (recommended)"],
  ["deep", "Most careful (slower)"],
] as const;

export function PurposeSection({ config, update, advanced }: SectionProps) {
  return (
    <div className="space-y-5">
      <Field label="What should this agent do?" hint="One or two sentences, in your own words.">
        {(p) => (
          <Textarea {...p} value={config.purpose ?? ""} onChange={(e) => update((c) => ({ ...c, purpose: e.target.value }))} />
        )}
      </Field>
      <Field label="Greeting" hint="The first thing callers hear, after the AI disclosure.">
        {(p) => (
          <Input {...p} value={config.greeting ?? ""} onChange={(e) => update((c) => ({ ...c, greeting: e.target.value }))} />
        )}
      </Field>
      <Field label="Greeting when the agent makes the call" hint="Optional. Default: “Hi, this is <business> calling.”">
        {(p) => (
          <Input
            {...p}
            value={config.outbound_greeting ?? ""}
            onChange={(e) => update((c) => ({ ...c, outbound_greeting: e.target.value }))}
          />
        )}
      </Field>
      {advanced && (
        <Card className="space-y-4 bg-surface-2">
          <h3 className="text-sm font-semibold">Advanced: thinking</h3>
          <Field label="Model">
            {(p) => (
              <Select
                {...p}
                value={config.advanced?.llm?.model ?? "balanced"}
                onChange={(e) =>
                  update((c) => ({ ...c, advanced: { ...c.advanced, llm: { ...c.advanced.llm, model: e.target.value } } }))
                }
              >
                {TIERS.map(([v, l]) => (
                  <option key={v} value={v}>
                    {l}
                  </option>
                ))}
              </Select>
            )}
          </Field>
          <Field label="Extra instructions" hint="Added to the agent's instructions. Can't override safety rules.">
            {(p) => (
              <Textarea
                {...p}
                value={config.advanced?.extra_instructions ?? ""}
                onChange={(e) => update((c) => ({ ...c, advanced: { ...c.advanced, extra_instructions: e.target.value } }))}
              />
            )}
          </Field>
        </Card>
      )}
    </div>
  );
}

// ---------------------------------------------------------------- 3. Personality

const TONES = [
  ["friendly", "Friendly", "Warm and welcoming."],
  ["professional", "Professional", "Polite and efficient."],
  ["calm", "Calm", "Gentle and reassuring."],
  ["upbeat", "Upbeat", "Energetic and positive."],
] as const;

export function PersonalitySection({ config, update }: SectionProps) {
  const p = config.personality;
  const set = (patch: Partial<NonNullable<AgentConfig["personality"]>>) =>
    update((c) => ({ ...c, personality: { ...c.personality, ...patch } }));
  return (
    <div className="space-y-5">
      <fieldset>
        <legend className="mb-2 text-sm font-medium">Tone</legend>
        <div className="grid gap-2 sm:grid-cols-2">
          {TONES.map(([value, label, desc]) => (
            <ChoiceCard key={value} name="tone" checked={(p.tone ?? "friendly") === value} onSelect={() => set({ tone: value })} title={label} body={desc} />
          ))}
        </div>
      </fieldset>
      <fieldset>
        <legend className="mb-2 text-sm font-medium">How much it says</legend>
        <div className="grid gap-2 sm:grid-cols-2">
          <ChoiceCard name="verbosity" checked={(p.verbosity ?? "brief") === "brief"} onSelect={() => set({ verbosity: "brief" })} title="Brief" body="Short answers. Best on the phone." />
          <ChoiceCard name="verbosity" checked={p.verbosity === "balanced"} onSelect={() => set({ verbosity: "balanced" })} title="A little more detail" body="Adds context when it helps." />
        </div>
      </fieldset>
      <Field label="Name the agent uses" hint="Optional, e.g. “Priya”. Callers are still told it's an AI.">
        {(props) => <Input {...props} value={p.persona_name ?? ""} onChange={(e) => set({ persona_name: e.target.value })} />}
      </Field>
    </div>
  );
}

function ChoiceCard({
  name,
  checked,
  onSelect,
  title,
  body,
}: {
  name: string;
  checked: boolean;
  onSelect: () => void;
  title: string;
  body: string;
}) {
  return (
    <label
      className={cn(
        "flex cursor-pointer gap-3 rounded-lg border p-3 text-sm transition-colors",
        checked ? "border-primary bg-primary/5" : "border-border hover:bg-surface-2",
      )}
    >
      <input type="radio" name={name} checked={checked} onChange={onSelect} className="mt-1" />
      <span>
        <span className="block font-medium">{title}</span>
        <span className="text-muted">{body}</span>
      </span>
    </label>
  );
}

// ---------------------------------------------------------------- 4. Voice

export function VoiceSection({ config, update }: SectionProps) {
  const voices = useVoices();
  const [playing, setPlaying] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const audio = useRef<HTMLAudioElement | null>(null);
  const v = config.voice;
  const rate = v.speaking_rate ?? 1;
  // A Hindi voice doesn't make the agent speak Hindi, so only voices for the agent's language.
  const language = (config.language ?? "en-US").split("-")[0]!;
  const speaks = (x: { languages: string[] }) => x.languages.some((l) => l.split("-")[0] === language);
  const offered = voices.data?.filter((x) => x.id === v.voice_id || speaks(x)) ?? [];

  async function preview(id: string) {
    audio.current?.pause();
    if (playing === id) {
      setPlaying(null);
      return;
    }
    setError(null);
    setPlaying(id);
    const res = await api.POST("/api/v1/voices/{voice_id}/preview", {
      params: { path: { voice_id: id } },
      body: { text: config.greeting || "Hi, thanks for calling. How can I help?", speaking_rate: rate },
      parseAs: "blob",
    });
    if (!res.response.ok || !res.data) {
      setPlaying(null);
      setError("Couldn't play a sample right now.");
      return;
    }
    const el = new Audio(URL.createObjectURL(res.data as Blob));
    audio.current = el;
    el.onended = () => setPlaying(null);
    await el.play();
  }

  return (
    <div className="space-y-5">
      {error && <Alert>{error}</Alert>}
      {v.voice_id && voices.data && voices.data.length > 0 && !voices.data.some((x) => x.id === v.voice_id) && (
        <Alert tone="warning">
          The voice chosen earlier isn&apos;t available any more. Callers hear the closest one until you pick another.
        </Alert>
      )}
      <div className="grid gap-2 sm:grid-cols-2" role="radiogroup" aria-label="Voice">
        {(offered.length ? offered : (voices.data ?? [])).map((voice) => {
          const selected = v.voice_id === voice.id;
          return (
            <div
              key={voice.id}
              className={cn(
                "flex items-center justify-between gap-2 rounded-lg border p-3 transition-colors",
                selected ? "border-primary bg-primary/5" : "border-border",
              )}
            >
              <label className="flex flex-1 cursor-pointer items-center gap-3 text-sm">
                <input
                  type="radio"
                  name="voice"
                  checked={selected}
                  onChange={() => update((c) => ({ ...c, voice: { ...c.voice, provider: "local", voice_id: voice.id } }))}
                />
                <span>
                  <span className="font-medium">{voice.name}</span>{" "}
                  {voice.recommended && <Badge tone="primary">Recommended</Badge>}
                  <span className="block text-muted">
                    {voice.gender === "female" ? "Female" : "Male"} · {voice.accent}
                  </span>
                </span>
              </label>
              <Button
                type="button"
                variant="ghost"
                aria-label={playing === voice.id ? `Stop ${voice.name}` : `Play a sample of ${voice.name}`}
                onClick={() => preview(voice.id)}
              >
                {playing === voice.id ? <Pause className="size-4" /> : <Play className="size-4" />}
              </Button>
            </div>
          );
        })}
      </div>
      <Field label={`Speaking speed: ${rate.toFixed(2)}×`}>
        {(p) => (
          <input
            {...p}
            type="range"
            min={0.8}
            max={1.2}
            step={0.05}
            value={rate}
            className="w-full"
            onChange={(e) => update((c) => ({ ...c, voice: { ...c.voice, speaking_rate: Number(e.target.value) } }))}
          />
        )}
      </Field>
    </div>
  );
}

// ---------------------------------------------------------------- 5. Knowledge

export function KnowledgeSection({ config, update, suggestions = [] }: SectionProps & { suggestions?: string[] }) {
  const kbs = useKnowledgeBases();
  const selected = new Set(config.knowledge_base_ids ?? []);
  const toggle = (id: string) =>
    update((c) => {
      const next = new Set(c.knowledge_base_ids ?? []);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return { ...c, knowledge_base_ids: [...next] };
    });
  return (
    <div className="space-y-4">
      <p className="text-sm text-muted">
        The agent answers questions from these documents. If something isn&apos;t in them, it says it doesn&apos;t know and
        offers a person. It never guesses.
      </p>
      {suggestions.length > 0 && (
        <p className="text-sm">
          Good to include: <span className="text-muted">{suggestions.join(" · ")}</span>
        </p>
      )}
      {kbs.data?.data.length ? (
        <ul className="space-y-2">
          {kbs.data.data.map((kb) => (
            <li key={kb.id}>
              <label className="flex cursor-pointer items-center gap-3 rounded-lg border border-border p-3 text-sm hover:bg-surface-2">
                <input type="checkbox" checked={selected.has(kb.id)} onChange={() => toggle(kb.id)} />
                <span className="font-medium">{kb.name}</span>
                {kb.description && <span className="text-muted">{kb.description}</span>}
              </label>
            </li>
          ))}
        </ul>
      ) : (
        <Alert tone="warning">
          No knowledge yet. You can skip this and add documents later under Knowledge.
        </Alert>
      )}
    </div>
  );
}

// ---------------------------------------------------------------- 6. Capabilities

const TOOL_LABELS: Record<string, string> = {
  get_hours: "Tell callers your opening hours",
  take_message: "Take a message for a callback",
  transfer_to_human: "Transfer to a person",
  get_menu: "Answer menu questions",
  check_availability: "Check availability",
  create_reservation: "Make reservations",
  cancel_reservation: "Cancel reservations",
  send_confirmation: "Send a confirmation message",
  get_appointment_slots: "Find appointment times",
  book_appointment: "Book appointments",
  reschedule_appointment: "Move appointments",
  cancel_appointment: "Cancel appointments",
  find_provider: "Say who callers can book with",
  verify_customer: "Verify the caller's identity",
  get_policy: "Look up a policy",
  get_claim: "Look up a claim",
  create_claim_request: "Start a claim request",
  schedule_callback: "Schedule a callback",
  search_properties: "Search properties",
  get_property: "Describe a property",
  schedule_viewing: "Book a site visit",
  send_property_details: "Send property details",
  get_order_status: "Check order status",
};

/** Everything the agent may do: each capability is a switch. Turning one on grants exactly
 *  the permissions it needs (the platform checks them on every use). */
export function CapabilitiesSection({ config, update }: SectionProps) {
  const catalog = useToolCatalog();
  const granted = new Map((config.tools ?? []).map((t) => [t.name, t]));
  const toggle = (tool: ToolInfo) =>
    update((c) => {
      const tools = c.tools ?? [];
      return granted.has(tool.name)
        ? { ...c, tools: tools.filter((t) => t.name !== tool.name) }
        : { ...c, tools: [...tools, { name: tool.name, scopes: tool.scopes }] };
    });
  const known = new Set(catalog.data?.map((t) => t.name));
  const unknown = [...granted.keys()].filter((n) => catalog.data && !known.has(n));
  const groups: [string, ToolInfo[]][] = [
    ["Answer and hand over", (catalog.data ?? []).filter((t) => ["get_hours", "take_message", "transfer_to_human"].includes(t.name))],
    ["Bookings and appointments", (catalog.data ?? []).filter((t) => t.source === "platform" && /reservation|appointment|availability|find_provider/.test(t.name))],
    ["Messages", (catalog.data ?? []).filter((t) => t.name === "send_confirmation")],
    ["Your connected systems", (catalog.data ?? []).filter((t) => t.source !== "platform")],
  ];
  return (
    <div className="space-y-6">
      <p className="text-sm text-muted">
        Switch on what this agent is allowed to do. Every action is checked by the platform before it runs, and
        anything that changes something (a booking, a message) is read back to the caller for a yes first.
      </p>
      {catalog.isLoading && <Skeleton className="h-40" />}
      {groups.map(([title, tools]) =>
        tools.length === 0 ? null : (
          <fieldset key={title} className="space-y-2">
            <legend className="mb-1 text-xs font-semibold tracking-wider text-muted uppercase">{title}</legend>
            {tools.map((tool) => {
              const on = granted.has(tool.name);
              return (
                <label
                  key={tool.name}
                  className={cn(
                    "flex cursor-pointer items-start gap-3 rounded-lg border p-3 text-sm transition-colors",
                    on ? "border-primary/50 bg-primary-soft/40" : "border-border hover:bg-surface-2",
                  )}
                >
                  <input type="checkbox" className="mt-0.5" checked={on} onChange={() => toggle(tool)} />
                  <span className="min-w-0 flex-1">
                    <span className="font-medium">{TOOL_LABELS[tool.name] ?? tool.name.replace(/_/g, " ")}</span>{" "}
                    {tool.asks_caller_first && <Badge tone="primary">Asks the caller first</Badge>}{" "}
                    {!tool.ready && <Badge tone="warning">{tool.needs ?? "Needs setup"}</Badge>}
                    {tool.source !== "platform" && (
                      <span className="mt-0.5 block text-xs text-muted">{tool.description}</span>
                    )}
                  </span>
                </label>
              );
            })}
          </fieldset>
        ),
      )}
      {unknown.length > 0 && (
        <Alert tone="warning">
          Not available yet (needs a system this platform can&apos;t reach): {unknown.map((n) => TOOL_LABELS[n] ?? n).join(", ")}.
          The agent offers a message or a person instead.
        </Alert>
      )}
    </div>
  );
}

// ---------------------------------------------------------------- 7. Business rules

export function RulesSection({ config, update }: SectionProps) {
  const rules = config.business_rules ?? [];
  const [draft, setDraft] = useState("");
  const add = () => {
    const text = draft.trim();
    if (!text) return;
    update((c) => ({ ...c, business_rules: [...(c.business_rules ?? []), text] }));
    setDraft("");
  };
  return (
    <div className="space-y-4">
      <p className="text-sm text-muted">Rules the agent always follows, e.g. &ldquo;Groups over 10 need a callback.&rdquo;</p>
      <ul className="space-y-2">
        {rules.map((r, i) => (
          <li key={`${i}-${r}`} className="flex items-start justify-between gap-2 rounded-lg border border-border p-3 text-sm">
            <span>{r}</span>
            <Button
              type="button"
              variant="ghost"
              aria-label="Remove rule"
              onClick={() => update((c) => ({ ...c, business_rules: (c.business_rules ?? []).filter((_, j) => j !== i) }))}
            >
              <X className="size-4" />
            </Button>
          </li>
        ))}
      </ul>
      <div className="flex gap-2">
        <Input
          aria-label="New rule"
          placeholder="Add a rule"
          value={draft}
          maxLength={300}
          onChange={(e) => setDraft(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter") {
              e.preventDefault();
              add();
            }
          }}
        />
        <Button type="button" variant="secondary" onClick={add}>
          Add
        </Button>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------- 8. Human handoff

const TRIGGERS = [
  ["caller_requests_human", "The caller asks for a person"],
  ["repeated_failure", "The agent can't help after trying twice"],
  ["tool_unavailable", "A system it needs is down"],
  ["high_frustration", "The caller is clearly upset"],
  ["sensitive_request", "The request is sensitive (complaints, legal, medical)"],
] as const;

export function HandoffSection({ config, update, advanced }: SectionProps) {
  const e = config.escalation;
  const triggers = new Set(e.triggers ?? []);
  const set = (patch: Partial<NonNullable<AgentConfig["escalation"]>>) =>
    update((c) => ({ ...c, escalation: { ...c.escalation, ...patch } }));
  return (
    <div className="space-y-5">
      <Field
        label="Transfer calls to"
        hint="A phone number in international format, e.g. +919800000000. Leave empty to take messages instead."
      >
        {(p) => <Input {...p} inputMode="tel" value={e.transfer_number ?? ""} onChange={(ev) => set({ transfer_number: ev.target.value.replace(/[\s-]/g, "") })} />}
      </Field>
      <fieldset className="space-y-2">
        <legend className="text-sm font-medium">Hand over when</legend>
        {TRIGGERS.map(([value, label]) => (
          <label key={value} className="flex items-center gap-2 text-sm">
            <input
              type="checkbox"
              checked={triggers.has(value)}
              onChange={(ev) => {
                const next = new Set(triggers);
                if (ev.target.checked) next.add(value);
                else next.delete(value);
                set({ triggers: [...next] });
              }}
            />
            {label}
          </label>
        ))}
      </fieldset>
      <Field label="Message after hours" hint="Optional. Said when callers ask for a person while you're closed.">
        {(p) => <Input {...p} value={e.after_hours_message ?? ""} onChange={(ev) => set({ after_hours_message: ev.target.value })} />}
      </Field>
      <Field
        label="Emergency number"
        hint="For clinics, e.g. 112. Callers who describe an emergency are told to ring it at once. Empty: off."
      >
        {(p) => (
          <Input
            {...p}
            inputMode="numeric"
            maxLength={6}
            value={config.safety?.emergency_number ?? ""}
            onChange={(ev) =>
              update((c) => ({ ...c, safety: { ...c.safety, emergency_number: ev.target.value.replace(/[^0-9]/g, "") } }))
            }
          />
        )}
      </Field>
      <Field label="Recording notice" hint="If set, calls are recorded and callers hear this first, e.g. “This call is recorded.”">
        {(p) => (
          <Input
            {...p}
            value={config.safety?.recording_notice ?? ""}
            onChange={(ev) => update((c) => ({ ...c, safety: { ...c.safety, recording_notice: ev.target.value } }))}
          />
        )}
      </Field>
      {advanced && (
        <Card className="grid gap-4 bg-surface-2 sm:grid-cols-2">
          <h3 className="text-sm font-semibold sm:col-span-2">Advanced: call handling</h3>
          <Field label="Longest call (minutes)">
            {(p) => (
              <Input
                {...p}
                type="number"
                min={1}
                max={60}
                value={Math.round((config.limits?.max_call_seconds ?? 900) / 60)}
                onChange={(ev) => update((c) => ({ ...c, limits: { ...c.limits, max_call_seconds: Number(ev.target.value) * 60 } }))}
              />
            )}
          </Field>
          <Field label="Wait after the caller stops talking (ms)" hint="Lower is snappier; higher interrupts less.">
            {(p) => (
              <Input
                {...p}
                type="number"
                min={100}
                max={3000}
                step={50}
                value={config.advanced?.endpointing_min_delay_ms ?? 400}
                onChange={(ev) =>
                  update((c) => ({ ...c, advanced: { ...c.advanced, endpointing_min_delay_ms: Number(ev.target.value) } }))
                }
              />
            )}
          </Field>
          <label className="flex items-center gap-2 text-sm sm:col-span-2">
            <input
              type="checkbox"
              checked={config.advanced?.interruptions_enabled ?? true}
              onChange={(ev) =>
                update((c) => ({ ...c, advanced: { ...c.advanced, interruptions_enabled: ev.target.checked } }))
              }
            />
            Callers can interrupt the agent while it speaks
          </label>
        </Card>
      )}
    </div>
  );
}
