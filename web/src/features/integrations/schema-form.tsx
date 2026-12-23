"use client";

import { Field, Input, Select, Textarea } from "@/components/ui/field";
import { ClosedDatesEditor, StaffEditor } from "@/features/integrations/staff-editor";

/**
 * Fields generated from a provider's settings or secrets schema (as the API publishes it),
 * so a new provider needs no new screen. Simple values get normal inputs; lists of words
 * are typed comma-separated; anything structured falls back to a JSON box.
 */

type Prop = {
  type?: string;
  title?: string;
  description?: string;
  default?: unknown;
  enum?: unknown[];
  items?: { type?: string };
  anyOf?: Prop[];
  minimum?: number;
  maximum?: number;
};
export type JsonSchema = { properties?: Record<string, Prop>; required?: string[] };
export type Values = Record<string, string | boolean>;

const LABELS: Record<string, [string, string?]> = {
  slot_minutes: ["Time between start times", "Minutes. 30 means 7:00, 7:30, 8:00…"],
  reservation_minutes: ["Table reservation length", "Minutes a table is held."],
  appointment_minutes: ["Appointment length", "Minutes."],
  seats_per_slot: ["Seats per time slot", "How many guests you can seat at the same start time."],
  parallel_appointments: ["Appointments at the same time", "e.g. number of chairs or staff."],
  max_party_size: ["Largest party the agent can book"],
  min_notice_minutes: ["Minimum notice", "Minutes before a booking starts. Later requests are refused."],
  days_ahead: ["Book up to", "Days ahead."],
  staff: ["People callers can book with", "Doctors, dentists, stylists. Leave empty if it doesn't matter who."],
  closed_dates: ["Closed on", "Holidays and other days off for everyone."],
  from_number: ["Send from number", "Your Twilio number, e.g. +14155550123"],
  account_sid: ["Account SID"],
  auth_token: ["Auth token"],
  host: ["Mail server", "e.g. smtp.gmail.com"],
  port: ["Port"],
  from_address: ["Send from address"],
  starttls: ["Use STARTTLS encryption"],
  username: ["Username"],
  password: ["Password"],
  url: ["Server address", "Must start with https://"],
  bearer_token: ["Access token", "Optional. Sent as a bearer token."],
  base_url: ["Your API address", "Must start with https://"],
  signing_secret: ["Signing secret", "At least 32 characters. Your server uses it to check requests came from us."],
  calendar_id: ["Calendar", "\"primary\" is your main calendar."],
};

function label(key: string, prop: Prop): [string, string | undefined] {
  const known = LABELS[key];
  if (known) return [known[0], known[1]];
  const words = key.replace(/_/g, " ");
  return [words.charAt(0).toUpperCase() + words.slice(1), prop.description];
}

function kind(prop: Prop): "text" | "number" | "bool" | "list" | "json" | "enum" {
  const p = prop.anyOf?.find((x) => x.type && x.type !== "null") ?? prop;
  if (p.enum) return "enum";
  if (p.type === "boolean") return "bool";
  if (p.type === "integer" || p.type === "number") return "number";
  if (p.type === "string") return "text";
  if (p.type === "array" && p.items?.type === "string") return "list";
  return "json";
}

/** Starting values: the schema's defaults (or the saved settings when editing). */
export function initialValues(schema: JsonSchema, saved: Record<string, unknown> = {}): Values {
  const out: Values = {};
  for (const [key, prop] of Object.entries(schema.properties ?? {})) {
    const v = key in saved ? saved[key] : prop.default;
    const k = kind(prop);
    if (k === "bool") out[key] = Boolean(v);
    else if (k === "list") out[key] = Array.isArray(v) ? v.join(", ") : "";
    else if (k === "json") out[key] = v === undefined ? "" : JSON.stringify(v, null, 2);
    else out[key] = v === undefined || v === null ? "" : String(v);
  }
  return out;
}

/** Values back into the JSON the API expects. Throws a readable message on bad JSON. */
export function toPayload(schema: JsonSchema, values: Values): Record<string, unknown> {
  const out: Record<string, unknown> = {};
  for (const [key, prop] of Object.entries(schema.properties ?? {})) {
    const v = values[key];
    const k = kind(prop);
    if (k === "bool") out[key] = Boolean(v);
    else if (v === "" || v === undefined) continue; // let the server apply its default
    else if (k === "number") out[key] = Number(v);
    else if (k === "list")
      out[key] = String(v)
        .split(",")
        .map((s) => s.trim())
        .filter(Boolean);
    else if (k === "json") {
      try {
        out[key] = JSON.parse(String(v));
      } catch {
        throw new Error(`${label(key, prop)[0]}: that isn't valid JSON.`);
      }
    } else out[key] = String(v);
  }
  return out;
}

export function SchemaFields({
  schema,
  values,
  onChange,
  secret = false,
  hide = [],
}: {
  schema: JsonSchema;
  values: Values;
  onChange: (next: Values) => void;
  secret?: boolean;
  hide?: string[];
}) {
  const required = new Set(schema.required ?? []);
  const set = (key: string, v: string | boolean) => onChange({ ...values, [key]: v });
  return (
    <>
      {Object.entries(schema.properties ?? {})
        .filter(([key]) => !hide.includes(key))
        .map(([key, prop]) => {
          const [name, hint] = label(key, prop);
          const k = kind(prop);
          if (k === "bool") {
            return (
              <label key={key} className="flex items-center gap-3 text-sm">
                <input type="checkbox" checked={Boolean(values[key])} onChange={(e) => set(key, e.target.checked)} />
                {name}
              </label>
            );
          }
          if (key === "staff" || key === "closed_dates") {
            const Editor = key === "staff" ? StaffEditor : ClosedDatesEditor;
            return (
              <Editor key={key} title={name} hint={hint} json={String(values[key] ?? "")} onChange={(v) => set(key, v)} />
            );
          }
          return (
            <Field key={key} label={name + (required.has(key) ? "" : " (optional)")} hint={k === "list" ? "Separate with commas." : hint}>
              {(p) =>
                k === "enum" ? (
                  <Select {...p} value={String(values[key] ?? "")} onChange={(e) => set(key, e.target.value)}>
                    {(prop.enum ?? prop.anyOf?.find((x) => x.enum)?.enum ?? []).map((o) => (
                      <option key={String(o)} value={String(o)}>
                        {String(o)}
                      </option>
                    ))}
                  </Select>
                ) : k === "json" ? (
                  <Textarea
                    {...p}
                    rows={8}
                    spellCheck={false}
                    className="font-mono text-xs"
                    value={String(values[key] ?? "")}
                    onChange={(e) => set(key, e.target.value)}
                  />
                ) : (
                  <Input
                    {...p}
                    type={secret ? "password" : k === "number" ? "number" : "text"}
                    autoComplete={secret ? "new-password" : "off"}
                    required={required.has(key)}
                    value={String(values[key] ?? "")}
                    onChange={(e) => set(key, e.target.value)}
                  />
                )
              }
            </Field>
          );
        })}
    </>
  );
}
