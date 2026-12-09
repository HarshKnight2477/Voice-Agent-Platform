"use client";

import Link from "next/link";
import { useState } from "react";
import { Alert, EmptyState, PageHeader, Skeleton } from "@/components/ui/card";
import { useMe } from "@/features/auth/session";
import { JOB_TEXT, usePlatformSettings, useServices, type Job, type TestResult } from "@/features/platform/api";
import { VendorCard } from "@/features/platform/connect";
import { JobCard } from "@/features/platform/jobs";
import { Changes, RulesCard } from "@/features/platform/rules";

/** Only for whoever runs the platform (the API checks this too). */
export default function AiServicesPage() {
  const { data: me } = useMe();
  const services = useServices();
  const settings = usePlatformSettings();
  const [results, setResults] = useState<Partial<Record<Job, TestResult | null>>>({});
  if (me && !me.is_operator) {
    return <EmptyState title="Page not found" body="This page is only for the person who runs the platform." />;
  }
  if (services.isError || settings.isError) return <Alert>This page couldn&apos;t be loaded. Try again in a moment.</Alert>;
  if (!services.data || !settings.data) return <Skeleton className="h-96" />;
  const { vendors, jobs, can_call } = services.data;
  const missing = jobs.filter((j) => !j.ready && j.job !== "search").map((j) => JOB_TEXT[j.job].verb);

  return (
    <div className="space-y-10">
      <PageHeader
        title="AI services"
        description="The online services that answer calls for every business here. Only you can see this page."
      />
      {me?.needs_two_step && (
        <Alert tone="warning">
          Turn on two-step sign-in before changing anything here: whoever can change this page decides where every
          caller&apos;s voice goes.{" "}
          <Link className="font-medium underline" href="/account">
            Go to your account
          </Link>
        </Alert>
      )}
      {!can_call && (
        <Alert tone="warning">
          Calls can&apos;t be answered yet. Still needed: {missing.join(", ")}. Connect a service, then choose what it does.
        </Alert>
      )}
      <section aria-labelledby="connect" className="space-y-4">
        <div>
          <h2 id="connect" className="font-display text-xl font-semibold">1. Connect a service</h2>
          <p className="text-sm text-muted">Paste a key. It is checked with the service before it is saved.</p>
        </div>
        <div className="grid items-start gap-4 lg:grid-cols-2">
          {vendors.map((v) => (
            <VendorCard key={v.id} vendor={v} inUse={jobs.filter((j) => j.vendor === v.id).map((j) => j.job)} />
          ))}
        </div>
      </section>
      <section aria-labelledby="use" className="space-y-4">
        <div>
          <h2 id="use" className="font-display text-xl font-semibold">2. Choose what does each job</h2>
          <p className="text-sm text-muted">
            Every switch is tested first with a small piece of real work. If the test fails, nothing changes.
          </p>
        </div>
        <div className="grid items-start gap-4 lg:grid-cols-2">
          {jobs.map((j) => (
            // Starts over when what is in use, or what could be used, changes.
            <JobCard
              key={[j.job, j.vendor, j.model, ...vendors.filter((v) => v.connection).map((v) => v.id)].join(":")}
              state={j}
              vendors={vendors}
              result={results[j.job] ?? null}
              onResult={(r) => setResults((old) => ({ ...old, [j.job]: r }))}
            />
          ))}
        </div>
      </section>
      <section aria-labelledby="rules" className="space-y-4">
        <h2 id="rules" className="font-display text-xl font-semibold">3. Who can use it</h2>
        <RulesCard settings={settings.data} />
      </section>
      <Changes />
    </div>
  );
}
