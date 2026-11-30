"use client";

/**
 * Talk to the agent from the browser. Starts a test call on the newest saved version
 * (POST /agents/{id}/test-calls), joins the LiveKit room with the microphone, plays the
 * agent's voice and shows live captions. Only this feature imports livekit-client, and it
 * is loaded on demand.
 */

import { Mic, PhoneOff } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import type { Room } from "livekit-client";
import { Button } from "@/components/ui/button";
import { Alert, Card } from "@/components/ui/card";
import { api, ApiError, unwrap } from "@/lib/api/client";

type Line = { who: "agent" | "you"; text: string; id: string };
type Status = "idle" | "connecting" | "live" | "ended";

export function TestCall({ agentId, versionId }: { agentId: string; versionId?: string }) {
  const [status, setStatus] = useState<Status>("idle");
  const [error, setError] = useState<string | null>(null);
  const [lines, setLines] = useState<Line[]>([]);
  const room = useRef<Room | null>(null);
  const audioHost = useRef<HTMLDivElement>(null);

  useEffect(() => () => void room.current?.disconnect(), []);

  async function start() {
    setError(null);
    setLines([]);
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
      r.on(lk.RoomEvent.TranscriptionReceived, (segments, participant) => {
        const who: Line["who"] = participant?.isLocal ? "you" : "agent";
        setLines((prev) => {
          const next = [...prev];
          for (const s of segments) {
            const i = next.findIndex((l) => l.id === s.id);
            const line = { who, text: s.text, id: s.id };
            if (i >= 0) next[i] = line;
            else next.push(line);
          }
          return next;
        });
      });
      r.on(lk.RoomEvent.Disconnected, () => setStatus("ended"));
      await r.connect(call.server_url, call.token);
      await r.localParticipant.setMicrophoneEnabled(true);
      setStatus("live");
    } catch (err) {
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
    setStatus("ended");
  }

  return (
    <Card className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h3 className="font-medium">Test call</h3>
          <p className="text-sm text-muted">Talk to your agent through your computer&apos;s microphone.</p>
        </div>
        {status === "live" || status === "connecting" ? (
          <Button variant="danger" onClick={hangUp} loading={status === "connecting"}>
            <PhoneOff className="size-4" aria-hidden /> Hang up
          </Button>
        ) : (
          <Button onClick={start}>
            <Mic className="size-4" aria-hidden /> {status === "ended" ? "Call again" : "Start test call"}
          </Button>
        )}
      </div>
      {error && <Alert>{error}</Alert>}
      <div ref={audioHost} hidden />
      {lines.length > 0 && (
        <ol className="max-h-72 space-y-2 overflow-y-auto rounded-md bg-surface-2 p-3 text-sm" aria-live="polite">
          {lines.map((l) => (
            <li key={l.id}>
              <span className="font-medium">{l.who === "agent" ? "Agent" : "You"}:</span> {l.text}
            </li>
          ))}
        </ol>
      )}
    </Card>
  );
}
