"use client";

import { PageHeader } from "@/components/ui/card";
import { TwoStepCard } from "@/features/account/two-step";
import { useMe } from "@/features/auth/session";

export default function AccountPage() {
  const { data: me } = useMe();
  return (
    <div className="max-w-2xl space-y-8">
      <PageHeader title="Your account" description={me ? `Signed in as ${me.email}.` : undefined} />
      <TwoStepCard />
    </div>
  );
}
