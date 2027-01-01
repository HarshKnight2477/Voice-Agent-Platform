"use client";

import { CalendarCheck, Phone, Users } from "lucide-react";
import Link from "next/link";
import { useMemo, useState } from "react";
import { Button } from "@/components/ui/button";
import { Alert, Badge, Card, EmptyState, PageHeader, Skeleton, Tabs } from "@/components/ui/card";
import { can, useMe } from "@/features/auth/session";
import { problemText, useBookings, useSentMessages, type Booking } from "@/features/integrations/api";
import { AddBooking, MoveBooking } from "@/features/bookings/booking-form";
import { DayCalendar } from "@/features/bookings/day-calendar";
import { useOrgKey } from "@/features/agents/queries";
import { api, unwrap } from "@/lib/api/client";
import { useQueryClient } from "@tanstack/react-query";

const VIEWS = ["Calendar", "List"] as const;

const RANGES = { Today: 1, "Next 7 days": 7, "Next 30 days": 30 } as const;
type Range = keyof typeof RANGES;

function startOfToday(): Date {
  const d = new Date();
  d.setHours(0, 0, 0, 0);
  return d;
}

const dayLabel = (d: Date) => {
  const today = startOfToday();
  const diff = Math.round((new Date(d).setHours(0, 0, 0, 0) - today.getTime()) / 86_400_000);
  const date = d.toLocaleDateString(undefined, { weekday: "long", day: "numeric", month: "long" });
  return diff === 0 ? `Today · ${date}` : diff === 1 ? `Tomorrow · ${date}` : date;
};

export default function BookingsPage() {
  const { data: me } = useMe();
  const [view, setView] = useState<(typeof VIEWS)[number]>("Calendar");
  const [range, setRange] = useState<Range>("Next 7 days");
  const [adding, setAdding] = useState<"booking" | "block" | null>(null);
  const from = useMemo(() => startOfToday().toISOString(), []);
  const days = RANGES[range];
  const bookings = useBookings(from, days);
  const messages = useSentMessages();
  const canCancel = can(me, "agents.write");

  const groups = useMemo(() => {
    const out = new Map<string, Booking[]>();
    for (const b of bookings.data ?? []) {
      const key = new Date(b.starts_at).toDateString();
      out.set(key, [...(out.get(key) ?? []), b]);
    }
    return [...out.entries()];
  }, [bookings.data]);
  const confirmed = (bookings.data ?? []).filter((b) => b.status === "confirmed" && b.source !== "block");
  const guests = confirmed.reduce((n, b) => n + (b.kind === "reservation" ? b.party_size : 0), 0);

  return (
    <div className="space-y-8">
      <PageHeader
        title="Bookings"
        description="What your agents and your team booked, and the confirmations sent."
        actions={
          <>
            <Link href="/integrations">
              <Button variant="ghost">Booking settings</Button>
            </Link>
            {canCancel && (
              <>
                <Button variant="secondary" onClick={() => setAdding("block")}>
                  Block time
                </Button>
                <Button onClick={() => setAdding("booking")}>Add booking</Button>
              </>
            )}
          </>
        }
      />

      {adding && <AddBooking key={adding} mode={adding} onDone={() => setAdding(null)} />}

      <Tabs tabs={VIEWS} value={view} onChange={setView} label="View" />
      {view === "Calendar" && <DayCalendar />}

      {view === "List" && (
      <>
      <div className="flex flex-wrap items-center justify-between gap-3">
        <Tabs tabs={Object.keys(RANGES) as Range[]} value={range} onChange={setRange} label="Time range" />
        {bookings.data && (
          <p className="text-sm text-muted">
            {confirmed.length} booking{confirmed.length === 1 ? "" : "s"}
            {guests > 0 && ` · ${guests} guest${guests === 1 ? "" : "s"}`}
          </p>
        )}
      </div>

      {bookings.isLoading && <Skeleton className="h-40" />}
      {bookings.isError && <Alert>Couldn&apos;t load bookings. Refresh to try again.</Alert>}
      {bookings.data?.length === 0 && (
        <EmptyState
          icon={<CalendarCheck className="size-6" />}
          title="No bookings in this period"
          body="When a caller books a table or an appointment, it appears here straight away. Make sure Bookings are switched on in Integrations and the agent can make reservations."
        />
      )}
      {groups.map(([key, list]) => (
        <section key={key} aria-label={dayLabel(new Date(key))} className="space-y-2">
          <h2 className="font-display text-lg font-semibold">{dayLabel(new Date(key))}</h2>
          <Card className="p-0">
            <ul className="divide-y divide-border">
              {list.map((b) => (
                <BookingRow key={b.id} booking={b} canCancel={canCancel} />
              ))}
            </ul>
          </Card>
        </section>
      ))}
      </>
      )}

      <section aria-labelledby="sent" className="space-y-2">
        <h2 id="sent" className="font-display text-lg font-semibold">
          Confirmations sent
        </h2>
        <Card className="p-0">
          {messages.data?.length ? (
            <ul className="divide-y divide-border text-sm">
              {messages.data.slice(0, 20).map((m) => (
                <li key={m.id} className="flex flex-wrap items-start justify-between gap-3 px-5 py-3">
                  <span className="min-w-0 flex-1">
                    <span className="font-medium">
                      {m.channel === "sms" ? "Text" : "Email"} to {m.to_address}
                    </span>
                    <span className="mt-0.5 block text-muted">{m.body}</span>
                    {m.error && <span className="block text-xs text-danger">{m.error}</span>}
                  </span>
                  <span className="flex flex-col items-end gap-1">
                    <Badge tone={m.status === "sent" ? "success" : m.status === "failed" ? "danger" : "neutral"}>
                      {m.provider === "local_outbox" ? "test only" : m.status}
                    </Badge>
                    <span className="text-xs text-muted">
                      {new Date(m.created_at).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" })}
                    </span>
                  </span>
                </li>
              ))}
            </ul>
          ) : (
            <p className="px-5 py-4 text-sm text-muted">
              {messages.isLoading ? "Loading…" : "No confirmations sent yet. Connect SMS or email under Integrations."}
            </p>
          )}
        </Card>
      </section>
    </div>
  );
}

function BookingRow({ booking: b, canCancel }: { booking: Booking; canCancel: boolean }) {
  const org = useOrgKey();
  const qc = useQueryClient();
  const [busy, setBusy] = useState(false);
  const [moving, setMoving] = useState(false);
  const block = b.source === "block";
  const [note, setNote] = useState<{ tone: "danger" | "warning"; text: string } | null>(null);
  const cancelled = b.status === "cancelled";
  const time = (d: string) => new Date(d).toLocaleTimeString(undefined, { hour: "numeric", minute: "2-digit" });

  async function cancel() {
    const question = block
      ? `Free the time at ${time(b.starts_at)} again?`
      : `Cancel ${b.customer_name}'s booking at ${time(b.starts_at)}? The caller isn't told automatically.`;
    if (!window.confirm(question)) return;
    setBusy(true);
    setNote(null);
    try {
      const r = unwrap(await api.POST("/api/v1/bookings/{booking_id}/cancel", { params: { path: { booking_id: b.id } } }));
      if (r.calendar === "not_removed") {
        setNote({ tone: "warning", text: "Cancelled here, but Google Calendar couldn't be updated. Remove the event there." });
      }
      await qc.invalidateQueries({ queryKey: [org, "bookings"] });
    } catch (err) {
      setNote({ tone: "danger", text: problemText(err) });
    } finally {
      setBusy(false);
    }
  }

  return (
    <li className="flex flex-wrap items-center gap-4 px-5 py-3">
      <span className={`w-20 shrink-0 font-display text-lg font-semibold ${cancelled ? "text-muted line-through" : ""}`}>
        {time(b.starts_at)}
      </span>
      <span className="min-w-0 flex-1">
        <span className={`block font-medium ${cancelled ? "text-muted" : ""}`}>{b.customer_name}</span>
        <span className="flex flex-wrap items-center gap-x-3 text-xs text-muted">
          {block ? (
            <span>
              Blocked until {time(b.ends_at)}
              {b.staff ? ` · ${b.staff}` : " · everybody"}
            </span>
          ) : b.kind === "reservation" ? (
            <span className="inline-flex items-center gap-1">
              <Users className="size-3.5" aria-hidden /> Table for {b.party_size}
            </span>
          ) : (
            <span>
              {b.service || "Appointment"}
              {b.staff && ` · ${b.staff}`}
            </span>
          )}
          {b.customer_phone && (
            <a className="inline-flex items-center gap-1 hover:underline" href={`tel:${b.customer_phone}`}>
              <Phone className="size-3.5" aria-hidden /> {b.customer_phone}
            </a>
          )}
          {!block && <span>Ref {b.reference}</span>}
          {!block && <span>{b.source === "call" ? "Booked on a call" : "Added by your team"}</span>}
        </span>
        {note && (
          <span className="mt-2 block">
            <Alert tone={note.tone}>{note.text}</Alert>
          </span>
        )}
      </span>
      <span className="flex items-center gap-2">
        {cancelled ? (
          <Badge>{block ? "Freed" : "Cancelled"}</Badge>
        ) : block ? (
          <Badge>Blocked</Badge>
        ) : (
          <Badge tone="success" dot>
            Confirmed
          </Badge>
        )}
        {canCancel && !cancelled && (
          <Button size="sm" variant="ghost" onClick={() => setMoving((m) => !m)}>
            Move
          </Button>
        )}
        {canCancel && !cancelled && (
          <Button size="sm" variant="ghost" className="text-danger" loading={busy} onClick={cancel}>
            {block ? "Free" : "Cancel"}
          </Button>
        )}
      </span>
      {moving && !cancelled && <MoveBooking booking={b} onDone={() => setMoving(false)} />}
    </li>
  );
}
