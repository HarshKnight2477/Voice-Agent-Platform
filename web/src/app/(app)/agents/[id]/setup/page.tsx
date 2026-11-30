"use client";

import { use, Suspense } from "react";
import { Wizard } from "@/features/agents/wizard";

export default function AgentSetupPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  return (
    <Suspense>
      <Wizard agentId={id} />
    </Suspense>
  );
}
