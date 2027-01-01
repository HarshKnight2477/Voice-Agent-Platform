"use client";

import { useQuery } from "@tanstack/react-query";
import { Check, Copy } from "lucide-react";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import { Alert, Card } from "@/components/ui/card";
import { useOrgKey } from "@/features/agents/queries";
import { formatWhen, useOrgTimezone } from "@/features/calls/api";
import { api, unwrap } from "@/lib/api/client";

function CopyLine({ value }: { value: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <span className="mt-1 flex flex-wrap items-center gap-2">
      <code className="rounded-md bg-surface-2 px-2.5 py-1 text-sm break-all">{value}</code>
      <Button
        type="button"
        size="sm"
        variant="secondary"
        aria-label={`Copy ${value}`}
        onClick={async () => {
          await navigator.clipboard.writeText(value);
          setCopied(true);
          setTimeout(() => setCopied(false), 2000);
        }}
      >
        {copied ? <Check className="size-3.5" aria-hidden /> : <Copy className="size-3.5" aria-hidden />}
        {copied ? "Copied" : "Copy"}
      </Button>
    </span>
  );
}

/** What to do at the phone provider, with this platform's own address filled in. */
export function HowToConnect({ numbers }: { numbers: string[] }) {
  const org = useOrgKey();
  const setup = useQuery({
    queryKey: [org, "phone-setup"],
    queryFn: async () => unwrap(await api.GET("/api/v1/phone-setup")),
    staleTime: 5 * 60_000,
  });
  if (!setup.data) return null;
  const address = setup.data.sip_address;
  return (
    <Card>
      <h2 className="font-display text-lg font-semibold">How to connect your number</h2>
      {!address && (
        <div className="mt-3">
          <Alert tone="warning">
            This server can&apos;t take calls from the phone network yet. You can prepare everything here; calls start
            arriving once whoever runs the platform sets its phone address (SIP_PUBLIC_ADDRESS).
          </Alert>
        </div>
      )}
      <ol className="mt-4 list-decimal space-y-4 pl-5 text-sm marker:font-semibold marker:text-accent">
        <li>
          <span className="font-medium">Have a number at an internet phone provider.</span>
          <span className="block text-muted">
            For example Vobiz, Plivo or Exotel. They ask for business documents, which can take a few days.
          </span>
        </li>
        <li>
          <span className="font-medium">Add that provider and the number below,</span> and choose the agent that answers.
          <span className="block text-muted">You make up the username and password. They prove that a call really comes from your provider.</span>
        </li>
        <li>
          <span className="font-medium">At the provider, send incoming calls to this address,</span> with the same username
          and password. It is usually called &ldquo;SIP trunk&rdquo;, &ldquo;SIP URI&rdquo; or &ldquo;origination&rdquo;.
          {address ? (
            (numbers.length ? numbers : ["<your number>"]).slice(0, 5).map((n) => <CopyLine key={n} value={`sip:${n}@${address}`} />)
          ) : (
            <span className="block text-muted">The address appears here once the server has one.</span>
          )}
        </li>
        <li>
          <span className="font-medium">Want to keep the number you have now?</span>
          <span className="block text-muted">
            Keep it with your mobile or landline company and forward its calls to the new number: always, or only when you
            don&apos;t answer.
          </span>
        </li>
        <li>
          <span className="font-medium">Call it.</span>
          <span className="block text-muted">The number&apos;s line below shows when a call came in. No call there means the provider isn&apos;t sending them here yet.</span>
        </li>
      </ol>
    </Card>
  );
}

/** When a call last came in on a number: the quickest proof that it is connected. */
export function LastCall({ number }: { number: string }) {
  const org = useOrgKey();
  const tz = useOrgTimezone();
  const calls = useQuery({
    queryKey: [org, "calls", "last-on", number],
    queryFn: async () =>
      unwrap(await api.GET("/api/v1/calls", { params: { query: { direction: "inbound", number, limit: 25 } } })),
    refetchInterval: 5_000,
  });
  if (!calls.data) return null;
  const last = calls.data.data.find((c) => c.to_number === number);
  return <span className="block">{last ? `Last call in: ${formatWhen(last.created_at, tz)}` : "No call has come in yet"}</span>;
}
