"use client";

import { useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { Button } from "@/components/ui/button";
import { Alert, Card } from "@/components/ui/card";
import { Field, Input, Select } from "@/components/ui/field";
import { useOrgKey } from "@/features/agents/queries";
import { dayIn } from "@/features/bookings/day-calendar";
import { problemText, useBookingCalendar, type Booking } from "@/features/integrations/api";
import { api, unwrap } from "@/lib/api/client";

const LENGTHS = [15, 20, 30, 45, 60, 90, 120, 180, 240, 480];
const lengthLabel = (m: number) => (m < 60 ? `${m} min` : m % 60 ? `${Math.floor(m / 60)} h ${m % 60} min` : `${m / 60} h`);

/** The business's clock, or this browser's while the business hasn't set one. */
export function useBusinessZone(): string {
  const saved = useBookingCalendar().data?.timezone ?? "UTC";
  return saved === "UTC" ? Intl.DateTimeFormat().resolvedOptions().timeZone : saved;
}

const clockIn = (zone: string, iso: string) =>
  new Intl.DateTimeFormat("en-GB", { timeZone: zone, hour: "2-digit", minute: "2-digit", hour12: false }).format(new Date(iso));

type Mode = "booking" | "block";

/** A walk-in, a booking made in person, or time nobody can book. */
export function AddBooking({ mode, onDone }: { mode: Mode; onDone: () => void }) {
  const org = useOrgKey();
  const qc = useQueryClient();
  const zone = useBusinessZone();
  const staff = useBookingCalendar().data?.staff ?? [];
  const [kind, setKind] = useState<"appointment" | "reservation">("appointment");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const block = mode === "block";

  async function save(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const f = new FormData(e.currentTarget);
    const text = (name: string) => String(f.get(name) ?? "").trim();
    setBusy(true);
    setError(null);
    try {
      unwrap(
        await api.POST("/api/v1/bookings", {
          body: {
            kind: block ? "block" : kind,
            day: text("day"),
            at: text("at"),
            minutes: Number(text("minutes")),
            timezone: zone,
            staff: text("staff"),
            customer_name: text("name"),
            customer_phone: text("phone"),
            service: text("service"),
            party_size: Number(text("party") || 1),
          },
        }),
      );
      await qc.invalidateQueries({ queryKey: [org, "bookings"] });
      onDone();
    } catch (err) {
      setError(problemText(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Card>
      <form className="space-y-4" onSubmit={save} aria-label={block ? "Block time" : "Add a booking"}>
        <div>
          <h2 className="font-display text-lg font-semibold">{block ? "Block time" : "Add a booking"}</h2>
          <p className="text-sm text-muted">
            {block
              ? "The agent doesn't offer this time to callers. Bookings already made stay."
              : "For walk-ins and bookings made in person. The agent sees it straight away."}
          </p>
        </div>
        <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
          <Field label="Day">{(p) => <Input {...p} name="day" type="date" defaultValue={dayIn(zone, new Date())} required />}</Field>
          <Field label="Time">{(p) => <Input {...p} name="at" type="time" defaultValue="10:00" required />}</Field>
          <Field label="How long">
            {(p) => (
              <Select {...p} name="minutes" defaultValue={block ? 60 : 30}>
                {LENGTHS.map((m) => (
                  <option key={m} value={m}>
                    {lengthLabel(m)}
                  </option>
                ))}
              </Select>
            )}
          </Field>
          {staff.length > 0 && (block || kind === "appointment") && (
            <Field label="With">
              {(p) => (
                <Select {...p} name="staff" defaultValue={block ? "" : staff[0]!.name}>
                  {block && <option value="">Everybody</option>}
                  {staff.map((s) => (
                    <option key={s.name}>{s.name}</option>
                  ))}
                </Select>
              )}
            </Field>
          )}
          {block ? (
            <Field label="Reason" hint="Optional. Callers don't hear it.">
              {(p) => <Input {...p} name="name" maxLength={100} placeholder="Staff meeting" />}
            </Field>
          ) : (
            <>
              <Field label="Kind">
                {(p) => (
                  <Select {...p} value={kind} onChange={(e) => setKind(e.target.value as typeof kind)}>
                    <option value="appointment">Appointment</option>
                    <option value="reservation">Table</option>
                  </Select>
                )}
              </Field>
              <Field label="Name">{(p) => <Input {...p} name="name" maxLength={100} required />}</Field>
              <Field label="Phone" hint="Optional. Lets them change it by calling.">
                {(p) => <Input {...p} name="phone" type="tel" maxLength={25} />}
              </Field>
              {kind === "reservation" ? (
                <Field label="Guests">{(p) => <Input {...p} name="party" type="number" min={1} max={500} defaultValue={2} required />}</Field>
              ) : (
                <Field label="What for" hint="Optional.">
                  {(p) => <Input {...p} name="service" maxLength={100} />}
                </Field>
              )}
            </>
          )}
        </div>
        {error && <Alert>{error}</Alert>}
        <div className="flex items-center gap-2">
          <Button type="submit" loading={busy}>
            {block ? "Block this time" : "Add booking"}
          </Button>
          <Button type="button" variant="ghost" onClick={onDone}>
            Close
          </Button>
          <span className="text-xs text-muted">Times are in {zone.replace(/_/g, " ")}.</span>
        </div>
      </form>
    </Card>
  );
}

/** Another time for a booking that is already there. */
export function MoveBooking({ booking: b, onDone }: { booking: Booking; onDone: () => void }) {
  const org = useOrgKey();
  const qc = useQueryClient();
  const zone = useBusinessZone();
  const staff = useBookingCalendar().data?.staff ?? [];
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const minutes = Math.round((Date.parse(b.ends_at) - Date.parse(b.starts_at)) / 60_000);

  async function save(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const f = new FormData(e.currentTarget);
    setBusy(true);
    setError(null);
    try {
      unwrap(
        await api.POST("/api/v1/bookings/{booking_id}/move", {
          params: { path: { booking_id: b.id } },
          body: {
            day: String(f.get("day")),
            at: String(f.get("at")),
            minutes,
            timezone: zone,
            staff: String(f.get("staff") ?? b.staff),
          },
        }),
      );
      await qc.invalidateQueries({ queryKey: [org, "bookings"] });
      onDone();
    } catch (err) {
      setError(problemText(err));
      setBusy(false);
    }
  }

  return (
    <form className="mt-3 flex w-full flex-wrap items-end gap-3" onSubmit={save} aria-label={`Move ${b.customer_name}`}>
      <Field label="New day">
        {(p) => <Input {...p} name="day" type="date" defaultValue={dayIn(zone, new Date(b.starts_at))} required />}
      </Field>
      <Field label="New time">{(p) => <Input {...p} name="at" type="time" defaultValue={clockIn(zone, b.starts_at)} required />}</Field>
      {staff.length > 0 && b.kind === "appointment" && (
        <Field label="With">
          {(p) => (
            <Select {...p} name="staff" defaultValue={b.staff}>
              {!staff.some((s) => s.name === b.staff) && <option value={b.staff}>{b.staff || "Not assigned"}</option>}
              {staff.map((s) => (
                <option key={s.name}>{s.name}</option>
              ))}
            </Select>
          )}
        </Field>
      )}
      <Button type="submit" size="sm" loading={busy}>
        Move
      </Button>
      <Button type="button" size="sm" variant="ghost" onClick={onDone}>
        Keep as it is
      </Button>
      {error && (
        <div className="w-full">
          <Alert>{error}</Alert>
        </div>
      )}
    </form>
  );
}
