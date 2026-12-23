"use client";

import { Plus, Trash2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/card";
import { Field, Input } from "@/components/ui/field";

type Range = { open: string; close: string };
type Person = {
  name: string;
  role?: string;
  helps_with?: string[];
  first_choice?: boolean;
  hours?: Record<string, Range[]>;
  appointment_minutes?: number | null;
  away?: string[];
};
type Closed = { day: string; reason?: string };

const DAYS = [
  ["mon", "Mon"],
  ["tue", "Tue"],
  ["wed", "Wed"],
  ["thu", "Thu"],
  ["fri", "Fri"],
  ["sat", "Sat"],
  ["sun", "Sun"],
] as const;

interface EditorProps {
  title: string;
  hint?: string;
  /** The value as JSON text, the way the generated form keeps structured settings. */
  json: string;
  onChange: (json: string) => void;
}

function read<T>(json: string): T[] {
  try {
    const v: unknown = JSON.parse(json || "[]");
    return Array.isArray(v) ? (v as T[]) : [];
  } catch {
    return [];
  }
}

const words = (text: string) =>
  text
    .split(",")
    .map((w) => w.trim())
    .filter(Boolean);

export function StaffEditor({ title, hint, json, onChange }: EditorProps) {
  const people = read<Person>(json);
  const save = (next: Person[]) => onChange(JSON.stringify(next));
  const change = (i: number, patch: Partial<Person>) => save(people.map((p, j) => (j === i ? { ...p, ...patch } : p)));
  return (
    <fieldset className="space-y-3 sm:col-span-2">
      <legend className="text-sm font-medium">{title}</legend>
      {hint && <p className="text-sm text-muted">{hint}</p>}
      {people.map((p, i) => (
        <PersonRow key={i} person={p} change={(patch) => change(i, patch)} remove={() => save(people.filter((_, j) => j !== i))} />
      ))}
      <Button type="button" variant="secondary" size="sm" onClick={() => save([...people, { name: "", role: "" }])}>
        <Plus className="size-4" aria-hidden /> Add a person
      </Button>
    </fieldset>
  );
}

function PersonRow({
  person: p,
  change,
  remove,
}: {
  person: Person;
  change: (patch: Partial<Person>) => void;
  remove: () => void;
}) {
  const hours = p.hours ?? {};
  const own = Object.keys(hours).length > 0;
  const setDay = (day: string, ranges: Range[]) => {
    const next = { ...hours, [day]: ranges };
    if (!ranges.length) delete next[day];
    change({ hours: next });
  };
  const who = p.name || "this person";
  return (
    <div className="space-y-3 rounded-lg border border-border p-3">
      <div className="grid gap-3 sm:grid-cols-[1fr_1fr_auto]">
        <Field label="Name">
          {(f) => <Input {...f} required value={p.name} placeholder="Dr. Rao" onChange={(e) => change({ name: e.target.value })} />}
        </Field>
        <Field label="What they do">
          {(f) => (
            <Input {...f} value={p.role ?? ""} placeholder="Skin specialist" onChange={(e) => change({ role: e.target.value })} />
          )}
        </Field>
        <Button type="button" variant="ghost" className="self-end" aria-label={`Remove ${who}`} onClick={remove}>
          <Trash2 className="size-4" aria-hidden />
        </Button>
      </div>
      <Field label="Callers need them for" hint="Separate with commas, e.g. rash, acne, itching. The agent picks the person from these words.">
        {(f) => (
          <Input
            {...f}
            key={p.name}
            defaultValue={(p.helps_with ?? []).join(", ")}
            onBlur={(e) => change({ helps_with: words(e.target.value) })}
          />
        )}
      </Field>
      <label className="flex items-center gap-2 text-sm">
        <input type="checkbox" checked={p.first_choice ?? false} onChange={(e) => change({ first_choice: e.target.checked })} />
        Sees callers who don&apos;t know who they need
      </label>
      <label className="flex items-center gap-2 text-sm">
        <input
          type="checkbox"
          checked={own}
          onChange={(e) =>
            change({
              hours: (e.target.checked
                ? Object.fromEntries(DAYS.slice(0, 5).map(([d]) => [d, [{ open: "09:00", close: "17:00" }]]))
                : {}),
            })
          }
        />
        Has their own days and hours
      </label>
      {own && (
        <ul className="space-y-2">
          {DAYS.map(([day, label]) => {
            const ranges = hours[day] ?? [];
            return (
              <li key={day} className="flex flex-wrap items-center gap-2 text-sm">
                <label className="flex w-16 items-center gap-2">
                  <input
                    type="checkbox"
                    checked={ranges.length > 0}
                    aria-label={`${who} works on ${label}`}
                    onChange={(e) => setDay(day, e.target.checked ? [{ open: "09:00", close: "17:00" }] : [])}
                  />
                  {label}
                </label>
                {ranges[0] ? (
                  <>
                    {(["open", "close"] as const).map((k) => (
                      <Input
                        key={k}
                        type="time"
                        className="w-32"
                        aria-label={`${who} ${k === "open" ? "starts" : "finishes"} on ${label}`}
                        value={ranges[0]![k].slice(0, 5)}
                        onChange={(e) => setDay(day, [{ ...ranges[0]!, [k]: e.target.value }, ...ranges.slice(1)])}
                      />
                    ))}
                    {ranges[1] && (
                      <Badge>
                        and {ranges[1].open.slice(0, 5)} to {ranges[1].close.slice(0, 5)}
                      </Badge>
                    )}
                  </>
                ) : (
                  <span className="text-muted">Day off</span>
                )}
              </li>
            );
          })}
        </ul>
      )}
      <DateList
        title="Away on"
        dates={p.away ?? []}
        onChange={(away) => change({ away: away })}
        label={`Add a day ${who} is away`}
      />
    </div>
  );
}

function DateList({
  title,
  dates,
  onChange,
  label,
}: {
  title: string;
  dates: string[];
  onChange: (dates: string[]) => void;
  label: string;
}) {
  return (
    <div className="flex flex-wrap items-center gap-2 text-sm">
      <span className="text-muted">{title}</span>
      {dates.map((d) => (
        <button
          key={d}
          type="button"
          aria-label={`Remove ${d}`}
          className="rounded-full border border-border px-2 py-0.5 hover:bg-surface-2"
          onClick={() => onChange(dates.filter((x) => x !== d))}
        >
          {d} ×
        </button>
      ))}
      <Input
        type="date"
        className="w-40"
        aria-label={label}
        value=""
        onChange={(e) => e.target.value && onChange([...new Set([...dates, e.target.value])].sort())}
      />
    </div>
  );
}

export function ClosedDatesEditor({ title, hint, json, onChange }: EditorProps) {
  const closed = read<Closed>(json);
  const save = (next: Closed[]) => onChange(JSON.stringify(next));
  return (
    <fieldset className="space-y-2 sm:col-span-2">
      <legend className="text-sm font-medium">{title}</legend>
      {hint && <p className="text-sm text-muted">{hint}</p>}
      {closed.map((c, i) => (
        <div key={i} className="flex flex-wrap items-center gap-2">
          <Input
            type="date"
            required
            className="w-44"
            aria-label="Closed on"
            value={c.day}
            onChange={(e) => save(closed.map((x, j) => (j === i ? { ...x, day: e.target.value } : x)))}
          />
          <Input
            className="min-w-40 flex-1"
            aria-label="Reason"
            placeholder="Reason, e.g. Christmas"
            maxLength={80}
            value={c.reason ?? ""}
            onChange={(e) => save(closed.map((x, j) => (j === i ? { ...x, reason: e.target.value } : x)))}
          />
          <Button type="button" variant="ghost" aria-label={`Remove ${c.day}`} onClick={() => save(closed.filter((_, j) => j !== i))}>
            <Trash2 className="size-4" aria-hidden />
          </Button>
        </div>
      ))}
      <Button type="button" variant="secondary" size="sm" onClick={() => save([...closed, { day: "", reason: "" }])}>
        <Plus className="size-4" aria-hidden /> Add a date
      </Button>
    </fieldset>
  );
}
