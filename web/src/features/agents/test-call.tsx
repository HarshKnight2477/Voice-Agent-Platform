"use client";

/**
 * Talk to the agent from the browser. Starts a test call (POST /agents/{id}/test-calls),
 * joins the LiveKit room with the microphone, plays the agent's voice and shows live
 * captions. Captions arrive as LiveKit text streams on the "lk.transcription" topic (the
 * agent framework's current mechanism; the older TranscriptionReceived event no longer
 * fires). Only this feature imports livekit-client, loaded on demand.
 */

import { Mic, MicOff, PhoneOff } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import type { Room } from "livekit-client";
import { LogoMark } from "@/components/brand/logo";
import { Button } from "@/components/ui/button";
import { Alert, Card } from "@/components/ui/card";
import { api, ApiError, unwrap } from "@/lib/api/client";
import { cn } from "@/lib/cn";

type Line = { who: "agent" | "you"; text: string; id: string; final: boolean };
/** Longer than a slow start; when every worker is full nobody ever joins. */
const AGENT_JOINS_WITHIN_MS = 20_000;

type Status = "idle" | "connecting" | "live" | "ended";

function elapsed(seconds: number): string {
  return `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`;
}

export function TestCall({ agentId, versionId }: { agentId: string; versionId?: string }) {
  const [status, setStatus] = useState<Status>("idle");
  const [error, setError] = useState<string | null>(null);
  const [lines, setLines] = useState<Line[]>([]);
  const [agentSpeaking, setAgentSpeaking] = useState(false);
  const [muted, setMuted] = useState(false);
  const [seconds, setSeconds] = useState(0);
  const room = useRef<Room | null>(null);
  const audioHost = useRef<HTMLDivElement>(null);
  const transcript = useRef<HTMLOListElement>(null);

  const noAnswer = useRef<ReturnType<typeof setTimeout>>(undefined);

  useEffect(
    () => () => {
      clearTimeout(noAnswer.current);
      void room.current?.disconnect();
    },
    [],
  );
  useEffect(() => {
    if (status !== "live") return;
    const t = setInterval(() => setSeconds((s) => s + 1), 1000);
    return () => clearInterval(t);
  }, [status]);
  useEffect(() => {
    transcript.current?.scrollTo({ top: transcript.current.scrollHeight });
  }, [lines]);

  async function start() {
    setError(null);
    setLines([]);
    setSeconds(0);
    setStatus("connecting");
    try {
      const call = unwrap(
        await api.POST("/api/v1/agents/{agent_id}/test-calls", {
          params: { path: { agent_id: agentId } },
          body: versionId ? { version_id: versionId } : {},
        }),
      );
      const lk = await import("livekit-client");
      const r = new lk.Room({ adaptiveStream: true });
      room.current = r;
      r.on(lk.RoomEvent.TrackSubscribed, (track) => {
        if (track.kind === lk.Track.Kind.Audio) audioHost.current?.appendChild(track.attach());
      });
      r.on(lk.RoomEvent.ActiveSpeakersChanged, (speakers) => {
        setAgentSpeaking(speakers.some((p) => !p.isLocal));
      });
      r.registerTextStreamHandler("lk.transcription", async (reader, participant) => {
        let text: string;
        try {
          text = await reader.readAll();
        } catch {
          return; // a stream can end early (e.g. the caller interrupted); skip it
        }
        const attrs = reader.info.attributes ?? {};
        const id = attrs["lk.segment_id"] ?? reader.info.id;
        const final = attrs["lk.transcription_final"] === "true";
        const who: Line["who"] = participant.identity === r.localParticipant.identity ? "you" : "agent";
        if (!text.trim()) return;
        setLines((prev) => {
          const i = prev.findIndex((l) => l.id === id);
          const line = { who, text, id, final };
          if (i < 0) return [...prev, line];
          const next = [...prev];
          next[i] = line;
          return next;
        });
      });
      r.on(lk.RoomEvent.Disconnected, () => {
        clearTimeout(noAnswer.current);
        setAgentSpeaking(false);
        setStatus("ended");
      });
      r.on(lk.RoomEvent.ParticipantConnected, () => clearTimeout(noAnswer.current));
      await r.connect(call.server_url, call.token);
      if (r.remoteParticipants.size === 0) {
        noAnswer.current = setTimeout(() => {
          setError("The agent didn't pick up. All lines may be busy: try again in a minute.");
          void r.disconnect();
        }, AGENT_JOINS_WITHIN_MS);
      }
      await r.localParticipant.setMicrophoneEnabled(true);
      setMuted(false);
      setStatus("live");
    } catch (err) {
      clearTimeout(noAnswer.current);
      await room.current?.disconnect();
      setStatus("idle");
      if (err instanceof ApiError) setError(err.problem.detail ?? err.problem.title);
      else if (err instanceof DOMException && err.name === "NotAllowedError")
        setError("Allow microphone access in your browser to talk to the agent.");
      else setError("Couldn't start the test call. Check that the voice services are running.");
    }
  }

  async function hangUp() {
    await room.current?.disconnect();
    room.current = null;
    setAgentSpeaking(false);
    setStatus("ended");
  }

  async function toggleMute() {
    const next = !muted;
    await room.current?.localParticipant.setMicrophoneEnabled(!next);
    setMuted(next);
  }

  const live = status === "live" || status === "connecting";
  const label =
    status === "connecting"
      ? "Connecting…"
      : status === "live"
        ? agentSpeaking
          ? "Agent is speaking"
          : "Listening… go ahead and talk"
        : status === "ended"
          ? "Call ended"
          : "Ready when you are";

  return (
    <Card className="overflow-hidden p-0">
      <div className="grid md:grid-cols-[18rem_1fr]">
        <div className="flex flex-col items-center justify-center gap-5 bg-nav px-6 py-10 text-nav-text">
          <div className="relative flex size-36 items-center justify-center">
            <span
              aria-hidden
              className={cn(
                "absolute inset-0 rounded-full transition-all duration-300",
                agentSpeaking ? "scale-110 opacity-70" : "scale-90 opacity-30",
              )}
              style={{ background: "radial-gradient(circle, var(--accent), transparent 70%)" }}
            />
            <span
              aria-hidden
              className="absolute inset-4 rounded-full opacity-60"
              style={{ background: "radial-gradient(circle at 35% 30%, var(--primary-strong), var(--nav-2) 75%)" }}
            />
            <LogoMark animated={agentSpeaking} className="relative size-14 rounded-2xl" />
          </div>
          <div className="text-center" aria-live="polite">
            <p className="font-medium">{label}</p>
            {status === "live" && <p className="mt-1 text-sm text-nav-muted tabular-nums">{elapsed(seconds)}</p>}
          </div>
          <div className="flex gap-2">
            {live ? (
              <>
                <Button
                  variant="secondary"
                  onClick={toggleMute}
                  disabled={status !== "live"}
                  aria-label={muted ? "Unmute microphone" : "Mute microphone"}
                >
                  {muted ? <MicOff className="size-4" /> : <Mic className="size-4" />}
                </Button>
                <Button variant="danger" onClick={hangUp} loading={status === "connecting"}>
                  <PhoneOff className="size-4" aria-hidden /> Hang up
                </Button>
              </>
            ) : (
              <Button variant="accent" size="lg" onClick={start}>
                <Mic className="size-4" aria-hidden /> {status === "ended" ? "Call again" : "Start test call"}
              </Button>
            )}
          </div>
        </div>

        <div className="flex min-h-72 flex-col">
          <div className="border-b border-border px-5 py-3">
            <h3 className="text-sm font-semibold">Live transcript</h3>
            <p className="text-xs text-muted">What you and the agent say appears here as you talk.</p>
          </div>
          {error && (
            <div className="p-4">
              <Alert>{error}</Alert>
            </div>
          )}
          <ol ref={transcript} className="flex-1 space-y-3 overflow-y-auto p-5 text-sm" aria-label="Transcript">
            {lines.length === 0 && !error && (
              <li className="text-muted">
                {status === "idle" ? "Start a call and say hello." : "Waiting for the first words…"}
              </li>
            )}
            {lines.map((l) => (
              <li key={l.id} className={l.who === "you" ? "flex justify-end" : "flex"}>
                <span
                  className={cn(
                    "max-w-[85%] rounded-2xl px-3.5 py-2",
                    l.who === "you" ? "rounded-br-sm bg-primary text-primary-fg" : "rounded-bl-sm bg-surface-2",
                    !l.final && "opacity-70",
                  )}
                >
                  {l.text}
                </span>
              </li>
            ))}
          </ol>
        </div>
      </div>
      <div ref={audioHost} hidden />
    </Card>
  );
}
