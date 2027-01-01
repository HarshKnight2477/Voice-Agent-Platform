"use client";

import { ChevronLeft, ChevronRight } from "lucide-react";
import { useMemo, useState } from "react";
import { Button } from "@/components/ui/button";
import { Alert, Badge, Card, Skeleton } from "@/components/ui/card";
import { useBookingCalendar, useBookings, type Booking } from "@/features/integrations/api";
import { cn } from "@/lib/cn";

const HOUR_PX = 72;
const DAY_KEYS = ["sun", "mon", "tue", "wed", "thu", "fri", "sat"] as const;
const DAY_MS = 86_400_000;

/** A calendar day in the business's time zone, as "YYYY-MM-DD". */
export function dayIn(zone: string, at: Date): string {
  return new Intl.DateTimeFormat("en-CA", { timeZone: zone, year: "numeric", month: "2-digit", day: "2-digit" }).format(at);
}

/** Minutes after midnight on the business's clock. */
export function minutesIn(zone: string, iso: string): number {
  const parts = new Intl.DateTimeFormat("en-GB", { timeZone: zone, hour: "2-digit", minute: "2-digit", hour12: false }).formatToParts(
    new Date(iso),
  );
  const get = (t: string) => Number(parts.find((p) => p.type === t)?.value ?? 0);
  return (get("hour") % 24) * 60 + get("minute");
}

const addDays = (day: string, n: number) => new Date(Date.parse(`${day}T12:00:00Z`) + n * DAY_MS).toISOString().slice(0, 10);
const say = (day: string, opts: Intl.DateTimeFormatOptions) =>
  new Date(`${day}T12:00:00Z`).toLocaleDateString(undefined, { timeZone: "UTC", ...opts });
const toMinutes = (t: string) => Number(t.slice(0, 2)) * 60 + Number(t.slice(3, 5));
const clock = (m: number) =>
  new Date(Date.UTC(2000, 0, 1, 0, m)).toLocaleTimeString(undefined, { timeZone: "UTC", hour: "numeric", minute: "2-digit" });

/** Time blocked for everybody shows in every column. */
const forAll = (b: Booking) => b.source === "block" && !b.staff;

/** One day as a diary: a column per doctor (or one column), filled in as calls come in. */
export function DayCalendar() {
  const setup = useBookingCalendar();
  const browserZone = Intl.DateTimeFormat().resolvedOptions().timeZone;
  const saved = setup.data?.timezone ?? "UTC";
  const zone = saved === "UTC" ? browserZone : saved;
  const today = dayIn(zone, new Date());
  const [picked, setPicked] = useState<string | null>(null);
  const day = picked ?? today;
  const week = useMemo(() => {
    const offset = (new Date(`${day}T12:00:00Z`).getUTCDay() + 6) % 7;
    const monday = addDays(day, -offset);
    return Array.from({ length: 7 }, (_, i) => addDays(monday, i));
  }, [day]);
  // From the evening before in UTC, so the whole week is covered in every time zone.
  const bookings = useBookings(`${addDays(week[0]!, -1)}T00:00:00.000Z`, 9);

  const byDay = useMemo(() => {
    const out = new Map<string, Booking[]>();
    for (const b of bookings.data ?? []) {
      if (b.status !== "confirmed") continue;
      const key = dayIn(zone, new Date(b.starts_at));
      out.set(key, [...(out.get(key) ?? []), b]);
    }
    return out;
  }, [bookings.data, zone]);

  if (setup.isLoading) return <Skeleton className="h-96" />;
  if (setup.isError || bookings.isError) return <Alert>Couldn&apos;t load the calendar. Refresh to try again.</Alert>;

  const list = byDay.get(day) ?? [];
  const staff = setup.data?.staff ?? [];
  const closed = setup.data?.closed_dates.find((c) => c.day === day);
  const key = DAY_KEYS[new Date(`${day}T12:00:00Z`).getUTCDay()]!;
  const columns = staff.length
    ? [
        ...staff.map((s) => ({ name: s.name, role: s.role, hours: s.hours[key], own: Object.keys(s.hours).length > 0 })),
        ...(list.some((b) => !forAll(b) && !staff.some((s) => s.name === b.staff))
          ? [{ name: "", role: "Not assigned", hours: undefined, own: false }]
          : []),
      ]
    : [{ name: "", role: "All bookings", hours: undefined, own: false }];
  const inColumn = (name: string) =>
    list.filter((b) => forAll(b) || (name ? b.staff === name : !staff.some((s) => s.name === b.staff)));

  const starts = [9 * 60, ...list.map((b) => minutesIn(zone, b.starts_at))];
  const ends = [18 * 60, ...list.map((b) => minutesIn(zone, b.starts_at) + length(b))];
  for (const s of staff) {
    for (const r of Object.values(s.hours).flat()) {
      starts.push(toMinutes(r.open));
      ends.push(toMinutes(r.close));
    }
  }
  const first = Math.floor(Math.min(...starts) / 60);
  const last = Math.min(24, Math.ceil(Math.max(...ends) / 60));
  const rows = Array.from({ length: last - first }, (_, i) => first + i);
  const top = (m: number) => ((m - first * 60) / 60) * HOUR_PX;
  const now = minutesIn(zone, new Date().toISOString());

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h2 className="font-display text-lg font-semibold">
          {day === today && "Today · "}
          {say(day, { weekday: "long", day: "numeric", month: "long" })}
        </h2>
        <div className="flex items-center gap-2">
          <Button size="sm" variant="secondary" onClick={() => setPicked(null)} disabled={day === today}>
            Today
          </Button>
          <Button size="sm" variant="ghost" aria-label="Previous week" onClick={() => setPicked(addDays(day, -7))}>
            <ChevronLeft className="size-4" aria-hidden />
          </Button>
          <Button size="sm" variant="ghost" aria-label="Next week" onClick={() => setPicked(addDays(day, 7))}>
            <ChevronRight className="size-4" aria-hidden />
          </Button>
        </div>
      </div>

      <div className="grid grid-cols-7 gap-1.5" role="group" aria-label="Day">
        {week.map((d) => {
          const n = byDay.get(d)?.filter((b) => b.source !== "block").length ?? 0;
          const shut = setup.data?.closed_dates.some((c) => c.day === d);
          return (
            <button
              key={d}
              type="button"
              aria-pressed={d === day}
              onClick={() => setPicked(d)}
              className={cn(
                "rounded-lg border px-1 py-2 text-center text-sm transition-colors",
                d === day ? "border-primary bg-primary-soft font-semibold" : "border-border hover:bg-surface-2",
              )}
            >
              <span className="block text-xs text-muted">{say(d, { weekday: "short" })}</span>
              <span className="block text-base">{say(d, { day: "numeric" })}</span>
              <span className="block truncate text-xs text-muted">{shut ? "Closed" : n ? `${n} booked` : "–"}</span>
            </button>
          );
        })}
      </div>

      {closed && <Alert tone="warning">Closed{closed.reason ? ` for ${closed.reason}` : ""}. The agent doesn&apos;t book this day.</Alert>}

      <Card className="overflow-x-auto p-0">
        <div className="min-w-[640px]">
          <div className="flex border-b border-border">
            <div className="w-16 shrink-0" />
            {columns.map((c) => {
              const off = c.own && !c.hours?.length;
              return (
                <div key={c.name || c.role} className="min-w-0 flex-1 border-l border-border px-3 py-2">
                  <p className="truncate text-sm font-semibold">{c.name || c.role}</p>
                  <p className="flex items-center gap-2 truncate text-xs text-muted">
                    {c.name && c.role}
                    {off && <Badge>Day off</Badge>}
                  </p>
                </div>
              );
            })}
          </div>
          <div className="relative flex" style={{ height: rows.length * HOUR_PX }}>
            <div className="w-16 shrink-0">
              {rows.map((h) => (
                <div key={h} className="pr-2 text-right text-xs text-muted" style={{ height: HOUR_PX }}>
                  {clock(h * 60)}
                </div>
              ))}
            </div>
            {columns.map((c) => (
              <ul key={c.name || c.role} aria-label={c.name || c.role} className="relative min-w-0 flex-1 border-l border-border bg-surface-2">
                {(closed ? [] : c.own ? (c.hours ?? []) : [{ open: `${String(first).padStart(2, "0")}:00`, close: `${last}:00` }]).map((r) => (
                  <li
                    key={r.open}
                    aria-hidden
                    className="absolute inset-x-0 bg-surface"
                    style={{ top: top(toMinutes(r.open)), height: top(toMinutes(r.close)) - top(toMinutes(r.open)) }}
                  />
                ))}
                {rows.map((h) => (
                  <li key={h} aria-hidden className="absolute inset-x-0 border-t border-border/70" style={{ top: top(h * 60) }} />
                ))}
                {place(inColumn(c.name), zone).map(({ b, lane, lanes }) => (
                  <Block key={b.id} b={b} zone={zone} top={top(minutesIn(zone, b.starts_at))} lane={lane} lanes={lanes} />
                ))}
              </ul>
            ))}
            {day === today && now >= first * 60 && now <= last * 60 && (
              <div aria-hidden className="pointer-events-none absolute right-0 left-16 border-t-2 border-danger" style={{ top: top(now) }} />
            )}
          </div>
        </div>
      </Card>
      <p className="text-xs text-muted">Times are in {zone.replace(/_/g, " ")}. Bookings the agent makes on a call are highlighted.</p>
    </div>
  );
}

const length = (b: Booking) => Math.max(15, (Date.parse(b.ends_at) - Date.parse(b.starts_at)) / 60_000);

/** Bookings at the same time go side by side. */
export function place(list: Booking[], zone: string): { b: Booking; lane: number; lanes: number }[] {
  const sorted = [...list].sort((a, b) => a.starts_at.localeCompare(b.starts_at));
  const ends: number[] = [];
  const out = sorted.map((b) => {
    const start = minutesIn(zone, b.starts_at);
    let lane = ends.findIndex((e) => e <= start);
    if (lane < 0) lane = ends.length;
    ends[lane] = start + length(b);
    return { b, lane };
  });
  return out.map((x) => ({ ...x, lanes: Math.max(1, ends.length) }));
}

function Block({ b, zone, top, lane, lanes }: { b: Booking; zone: string; top: number; lane: number; lanes: number }) {
  const onCall = b.source === "call";
  const blocked = b.source === "block";
  const short = length(b) < 40; // one line only
  return (
    <li
      className={cn(
        "absolute truncate rounded-md border-l-4 px-2 py-1 text-xs",
        blocked ? "border-border bg-surface-2 text-muted" : onCall ? "border-success bg-success/15" : "border-primary bg-primary-soft",
      )}
      style={{
        top: top + 1,
        height: (length(b) / 60) * HOUR_PX - 3,
        left: `calc(${(lane / lanes) * 100}% + 3px)`,
        width: `calc(${100 / lanes}% - 6px)`,
      }}
      title={blocked ? `Blocked: ${b.customer_name}` : `${b.customer_name}${b.customer_phone ? `, ${b.customer_phone}` : ""}, reference ${b.reference}`}
    >
      <span className={cn("truncate font-semibold", short ? "inline" : "block")}>{b.customer_name}</span>
      <span className={cn("truncate text-muted", short ? "inline" : "block")}>
        {short && " · "}
        {clock(minutesIn(zone, b.starts_at))}
        {b.kind === "reservation" ? ` · table for ${b.party_size}` : ""}
        {onCall ? " · by phone" : ""}
      </span>
    </li>
  );
}
