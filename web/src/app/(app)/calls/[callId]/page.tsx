"use client";

import { ArrowLeft, Bot, Cog, Download, Phone, User, Wrench } from "lucide-react";
import Link from "next/link";
import { useParams } from "next/navigation";
import { Alert, Badge, Card, PageHeader, Skeleton, StatCard } from "@/components/ui/card";
import { useAgents } from "@/features/agents/queries";
import { can, useMe } from "@/features/auth/session";
import {
  type CallDetail,
  DIRECTION_LABEL,
  OUTCOME_LABEL,
  type Outcome,
  USAGE_LABEL,
  formatClock,
  formatCost,
  formatDuration,
  formatQuantity,
  formatWhen,
  statusTone,
  useCall,
  useOrgTimezone,
  useRecording,
} from "@/features/calls/api";
import { useBookingOfCall } from "@/features/integrations/api";
import { cn } from "@/lib/cn";

const END_REASON: Record<string, string> = {
  caller_hung_up: "The caller hung up",
  agent_ended_call: "The agent ended the call",
  transferred_to_human: "Handed to a person",
  silence_timeout: "Nobody spoke, so the call ended",
  call_time_limit: "The call reached its time limit",
  model_unavailable: "The AI model wasn't available, so the agent apologised and ended the call",
  speech_unavailable: "Speech wasn't working, so the agent apologised and ended the call",
  connection_lost: "The connection was lost",
  all_lines_busy: "All your lines were busy, so the caller was asked to call back",
  never_connected: "The call never connected",
  setup_failed: "The agent couldn't be started",
  not_set_up: "The platform's AI services aren't connected yet",
  agent_error: "Something went wrong on our side",
};

type Item =
  | { kind: "line"; key: string; at: string; seq: number; role: string; text: string; latency: number | null }
  | { kind: "event"; key: string; at: string; seq: number; type: string; data: Record<string, unknown> };

const ms = (v: unknown) => {
  const n = Number(v);
  return Number.isFinite(n) ? (n >= 1000 ? `${(n / 1000).toFixed(1)} s` : `${Math.round(n)} ms`) : "?";
};
const words = (v: unknown) => String(v ?? "").replaceAll("_", " ");

/** One line for a timeline event, or null for events that add nothing to the transcript. */
function describe(type: string, d: Record<string, unknown>): string | null {
  switch (type) {
    case "user_turn":
    case "workflow_readback":
      return null;
    case "greeting":
      return "Greeting played";
    case "recording_started":
      return "Recording started";
    case "llm_response":
      return `AI model answered in ${ms(d.latency_ms)}${d.tier ? ` (${words(d.tier)} model)` : ""}`;
    case "llm_error":
      return `AI model didn't answer${d.error ? ` (${words(d.error)})` : ""}`;
    case "tool":
      return `Used ${words(d.name)}: ${words(d.outcome)} in ${ms(d.latency_ms)}`;
    case "knowledge_search":
      return `Searched the business's documents${d.results != null ? ` (${d.results} found)` : ""}`;
    case "workflow_started":
      return `Started the ${words(d.workflow)} steps`;
    case "workflow_action":
      return `${words(d.workflow)}: ${words(d.outcome)}`;
    case "workflow_done":
      return `Finished the ${words(d.workflow)} steps`;
    case "workflow_time_taken":
      return "The chosen time wasn't free, so other times were offered";
    case "workflow_invalid_answer":
      return `An answer for ${words(d.slot)} didn't fit and was asked again`;
    case "promise_replaced":
      return "A reply that promised to check later was replaced with the next question";
    case "silence_reprompt":
      return "The caller went quiet, so the agent checked they were still there";
    case "silence_timeout":
      return "Nobody spoke, so the call ended";
    case "speech_error":
      return d.service === "tts" ? "The agent's voice failed for a moment" : "The caller's words couldn't be transcribed";
    case "speech_unavailable":
      return d.service === "tts" ? "The agent's voice stopped working" : "Transcription stopped working";
    case "model_unavailable":
      return "The AI model stayed unavailable, so the agent said goodbye";
    case "turn_timing":
      return d.speaker === "caller"
        ? `Speech to text ${ms(d.stt_ms)}${d.end_of_turn_ms != null ? `, end of turn detected after ${ms(d.end_of_turn_ms)}` : ""}`
        : `Agent started speaking ${ms(d.response_ms)} after the caller stopped` +
            (d.llm_first_token_ms != null ? ` (model ${ms(d.llm_first_token_ms)}` : "") +
            (d.tts_first_audio_ms != null ? `, voice ${ms(d.tts_first_audio_ms)}` : "") +
            (d.llm_first_token_ms != null ? ")" : "");
    default:
      return words(type).replace(/^./, (c) => c.toUpperCase());
  }
}

/** Within one turn (same time): what the caller said, then what happened, then the reply. */
function rank(it: Item): number {
  return it.kind === "event" ? 1 : it.role === "agent" ? 2 : 0;
}

function average(values: number[]): number | null {
  return values.length ? values.reduce((a, b) => a + b, 0) / values.length : null;
}

export default function CallInspectorPage() {
  const { callId } = useParams<{ callId: string }>();
  const { data: me } = useMe();
  const tz = useOrgTimezone();
  const agents = useAgents();
  const call = useCall(callId);
  const canListen = can(me, "recordings.read");
  const recording = useRecording(callId, canListen);

  if (call.isLoading) return <Skeleton className="h-96" />;
  if (call.isError || !call.data)
    return <Alert>This call couldn&apos;t be found. It may belong to another business, or it was deleted.</Alert>;
  const c = call.data;
  const agent = agents.data?.data.find((a) => a.id === c.agent_id);
  const who = c.direction === "outbound" ? c.to_number : c.from_number;
  const timings = c.timeline.filter((e) => e.type === "turn_timing");
  const response =
    c.avg_response_ms ?? average(timings.map((e) => Number(e.data.response_ms)).filter(Number.isFinite));
  const model = average(
    c.timeline.filter((e) => e.type === "llm_response").map((e) => Number(e.data.latency_ms)).filter(Number.isFinite),
  );

  return (
    <div className="space-y-6">
      <Link href="/calls" className="inline-flex items-center gap-1.5 text-sm text-muted hover:text-text">
        <ArrowLeft className="size-4" /> All calls
      </Link>
      <PageHeader
        eyebrow={formatWhen(c.created_at, tz)}
        title={`${DIRECTION_LABEL[c.direction] ?? "Call"}${who ? ` from ${who}` : ""}`.replace(
          "Outgoing call from",
          "Outgoing call to",
        )}
        description={`${agent?.name ?? "Agent"} · ${c.end_reason ? (END_REASON[c.end_reason] ?? words(c.end_reason)) : "Still going"}`}
        actions={
          <>
            {c.outcome && c.outcome in OUTCOME_LABEL && <Badge tone={c.outcome === "task_completed" ? "success" : "neutral"}>{OUTCOME_LABEL[c.outcome as Outcome] ?? c.outcome}</Badge>}
            <Badge tone={statusTone(c.status)} dot={c.status === "in_progress"}>
              {words(c.status)}
            </Badge>
          </>
        }
      />

      {c.details_deleted_at && (
        <Alert tone="warning">
          What was said, the recording and the caller&apos;s number were deleted on{" "}
          {formatWhen(c.details_deleted_at, tz)}, because your business doesn&apos;t keep them longer.
        </Alert>
      )}

      <WhatHappened call={c} who={who ?? null} tz={tz} />

      {canListen && <Recording state={recording.data} loading={recording.isLoading} canDownload={can(me, "recordings.download")} />}

      {!c.details_deleted_at && (
        <Card>
          <h2 className="mb-4 font-display text-lg font-semibold">What was said</h2>
          <Timeline call={c} tz={tz} technical={false} />
        </Card>
      )}

      <details className="group space-y-6">
        <summary className="cursor-pointer text-sm font-medium text-muted hover:text-text">
          Technical details: speed, AI usage and every step
        </summary>
      <div className="mt-4 grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
        <StatCard label="Duration" value={formatDuration(c.duration_seconds)} hint={`${c.turns} caller turns`} />
        <StatCard
          label="Agent response"
          value={response != null ? ms(response) : "-"}
          hint={`Average, from the caller stopping to the agent speaking${c.slowest_response_ms != null ? `. Slowest ${ms(c.slowest_response_ms)}` : ""}`}
        />
        <StatCard label="AI model" value={model != null ? ms(model) : "-"} hint="Average time to write a reply" />
        {c.cost_usd != null ? (
          <StatCard
            label="Cost"
            value={formatCost(c.cost_usd)}
            hint={c.cost_complete === false ? "At least this: some usage has no price set" : "What the providers charge for this call"}
          />
        ) : (
          <StatCard label="AI usage" value={(c.input_tokens + c.output_tokens).toLocaleString()} hint={`${c.input_tokens.toLocaleString()} in, ${c.output_tokens.toLocaleString()} out (tokens)`} />
        )}
      </div>

      <div className="grid gap-6 lg:grid-cols-[1fr_20rem]">
        {!c.details_deleted_at && (
          <Card>
            <h2 className="mb-4 font-display text-lg font-semibold">Timeline</h2>
            <Timeline call={c} tz={tz} technical />
          </Card>
        )}
        <div className="space-y-6">
        {!c.details_deleted_at && <Card className="h-fit">
          <h2 className="mb-3 font-display text-lg font-semibold">Tools used</h2>
          {c.tools.length === 0 ? (
            <p className="text-sm text-muted">No tools were used on this call.</p>
          ) : (
            <ul className="space-y-2 text-sm">
              {c.tools.map((t, i) => (
                <li key={i} className="flex items-start justify-between gap-2">
                  <span>
                    <span className="font-medium">{words(t.tool)}</span>
                    <span className="block text-xs text-muted">
                      {formatClock(t.at, tz)} · {ms(t.latency_ms)}
                      {t.attempts > 1 ? ` · ${t.attempts} tries` : ""}
                      {t.error_code ? ` · ${words(t.error_code)}` : ""}
                    </span>
                  </span>
                  <Badge tone={t.outcome === "ok" ? "success" : t.outcome === "confirmation_required" ? "primary" : "warning"}>
                    {words(t.outcome)}
                  </Badge>
                </li>
              ))}
            </ul>
          )}
        </Card>}
        <Usage call={c} />
        </div>
      </div>
      </details>
    </div>
  );
}

const SUMMARY: Record<string, string> = {
  task_completed: "The agent did what the caller asked for.",
  message_taken: "The agent took a message. The caller expects to hear back.",
  transferred: "The agent put the caller through to a person.",
  answered: "The agent answered the caller's questions.",
  no_conversation: "The caller didn't say anything the agent could act on.",
};

/** What the owner needs to know, before any transcript: the result and what to do next. */
function WhatHappened({ call: c, who, tz }: { call: CallDetail; who: string | null; tz?: string }) {
  const has = (type: string) => c.timeline.some((e) => e.type === type);
  const booking = useBookingOfCall(c.id);
  const urgent = has("emergency_advice");
  const notConnected = has("transfer_failed") && c.outcome !== "transferred";
  const failed = c.status === "failed";
  const going = c.status === "created" || c.status === "in_progress";
  const callBack = who && c.direction !== "test" && (urgent || notConnected || failed || c.outcome === "message_taken");
  return (
    <Card className="space-y-3">
      <h2 className="font-display text-lg font-semibold">What happened</h2>
      {urgent && (
        <Alert>The caller described what sounds like an emergency. The agent told them to call the emergency number.</Alert>
      )}
      {notConnected && <Alert tone="warning">The caller asked for a person, but nobody could be reached.</Alert>}
      <p className="text-sm">
        {going
          ? "This call is still going."
          : failed
            ? `${(c.end_reason && END_REASON[c.end_reason]) ?? "The call was cut short"}.`
            : urgent
              ? "Read what was said, and call them if you can."
              : (SUMMARY[c.outcome ?? ""] ?? "The call ended.")}{" "}
        {!going && <span className="text-muted">It lasted {formatDuration(c.duration_seconds)}.</span>}
      </p>
      {booking && (
        <p className="text-sm">
          <span className="font-medium">{booking.status === "cancelled" ? "Booked, then cancelled:" : "Booked:"}</span> {booking.customer_name},{" "}
          {formatWhen(booking.starts_at, tz)}
          {booking.staff && ` with ${booking.staff}`}
          {booking.kind === "reservation" && `, table for ${booking.party_size}`}
        </p>
      )}
      <div className="flex flex-wrap items-center gap-4 text-sm">
        {who && c.direction !== "test" && (
          <a className={cn("inline-flex items-center gap-1.5 hover:underline", callBack ? "font-semibold text-primary" : "text-muted")} href={`tel:${who}`}>
            <Phone className="size-4" aria-hidden /> {callBack ? `Call ${who} back` : who}
          </a>
        )}
        {c.outcome === "message_taken" && (
          <Link href="/messages" className="font-medium text-primary hover:underline">
            Read the message
          </Link>
        )}
        {booking && (
          <Link href="/bookings" className="font-medium text-primary hover:underline">
            See your bookings
          </Link>
        )}
      </div>
    </Card>
  );
}

function Usage({ call: c }: { call: CallDetail }) {
  return (
    <Card className="h-fit">
      <h2 className="mb-3 font-display text-lg font-semibold">Usage</h2>
      {c.usage.length === 0 ? (
        <p className="text-sm text-muted">Usage is worked out when the call ends.</p>
      ) : (
        <ul aria-label="Usage" className="space-y-2 text-sm">
          {c.usage.map((u) => (
            <li key={`${u.kind}-${u.provider}-${u.model}`} className="flex items-start justify-between gap-2">
              <span>
                <span className="font-medium">{USAGE_LABEL[u.kind] ?? words(u.kind)}</span>
                <span className="block text-xs text-muted">
                  {words(u.provider)}
                  {u.model !== "*" && u.model !== u.provider ? ` · ${u.model}` : ""}
                </span>
              </span>
              <span className="text-right">
                {formatQuantity(u)}
                {c.cost_usd != null && (
                  <span className="block text-xs text-muted">{u.cost_usd != null ? formatCost(u.cost_usd) : "no price set"}</span>
                )}
              </span>
            </li>
          ))}
        </ul>
      )}
    </Card>
  );
}

function Recording({
  state,
  loading,
  canDownload,
}: {
  state: { status: string; audio_url: string | null; error: string | null } | null | undefined;
  loading: boolean;
  canDownload: boolean;
}) {
  if (loading) return <Skeleton className="h-20" />;
  if (!state) return null; // this call wasn't recorded
  return (
    <Card className="space-y-2">
      <div className="flex items-center justify-between gap-2">
        <h2 className="font-display text-lg font-semibold">Recording</h2>
        {state.audio_url && canDownload && (
          <a href={`${state.audio_url}?download=true`} className="inline-flex items-center gap-1.5 text-sm text-primary hover:underline">
            <Download className="size-4" /> Download
          </a>
        )}
      </div>
      {state.audio_url ? (
        <audio controls preload="none" src={state.audio_url} className="w-full" aria-label="Call recording" />
      ) : (
        <p className="text-sm text-muted">
          {state.status === "failed" ? "The recording couldn't be saved." : "The recording is being prepared. It appears here in a minute."}
        </p>
      )}
    </Card>
  );
}

function Timeline({ call: c, tz, technical }: { call: CallDetail; tz?: string; technical: boolean }) {
  const items: Item[] = [
    ...(c.transcript ?? []).map(
      (t): Item => ({ kind: "line", key: `l${t.seq}`, at: t.at, seq: t.seq, role: t.role, text: t.text, latency: t.latency_ms }),
    ),
    ...(technical ? c.timeline : []).map((e): Item => ({ kind: "event", key: `e${e.seq}`, at: e.at, seq: e.seq, type: e.type, data: e.data })),
  ].sort((a, b) => a.at.localeCompare(b.at) || rank(a) - rank(b) || a.seq - b.seq);

  return (
    <div className="space-y-3">
      {c.transcript === null && (
        <Alert tone="warning">Your role can see what happened on calls, but not what was said.</Alert>
      )}
      {items.length === 0 && <p className="text-sm text-muted">Nothing has happened on this call yet.</p>}
      <ol className="space-y-2.5">
        {items.map((it) => {
          if (it.kind === "line") {
            const agent = it.role === "agent";
            return (
              <li key={it.key} className={cn("flex gap-2.5", !agent && "flex-row-reverse")}>
                <span className={cn("mt-1 flex size-7 shrink-0 items-center justify-center rounded-full", agent ? "bg-primary-soft text-primary" : "bg-surface-2 text-muted")}>
                  {agent ? <Bot className="size-4" /> : <User className="size-4" />}
                </span>
                <div className={cn("max-w-[80%] rounded-xl px-3.5 py-2 text-sm", agent ? "bg-primary-soft/60" : "bg-surface-2")}>
                  {/* Plain text only: transcripts are never rendered as HTML. */}
                  <p className="whitespace-pre-wrap">{it.text}</p>
                  <p className="mt-1 text-xs text-muted">
                    {agent ? "Agent" : "Caller"} · {formatClock(it.at, tz)}
                    {technical && agent && it.latency != null && it.latency > 0 ? ` · reply ready in ${ms(it.latency)}` : ""}
                  </p>
                </div>
              </li>
            );
          }
          const text = describe(it.type, it.data);
          if (!text) return null;
          const Icon = it.type === "tool" ? Wrench : Cog;
          return (
            <li key={it.key} className="flex items-center gap-2 pl-1 text-xs text-muted">
              <Icon aria-hidden className="size-3.5 shrink-0" />
              <span>
                {formatClock(it.at, tz)} · {text}
              </span>
            </li>
          );
        })}
      </ol>
    </div>
  );
}
