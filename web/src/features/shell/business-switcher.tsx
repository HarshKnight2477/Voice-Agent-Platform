"use client";

import { useQueryClient } from "@tanstack/react-query";
import { useRouter } from "next/navigation";
import { useState } from "react";
import type { Me } from "@/features/auth/session";
import { api, unwrap } from "@/lib/api/client";

/** Which business is open. Someone who belongs to several can change it here. */
export function BusinessSwitcher({ me }: { me: Me }) {
  const qc = useQueryClient();
  const router = useRouter();
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);
  const active = me.memberships.find((m) => m.organization_id === me.active_organization_id);

  async function open(id: string) {
    setBusy(true);
    setFailed(false);
    try {
      unwrap(await api.POST("/api/v1/auth/switch-organization", { body: { organization_id: id } }));
      qc.clear(); // nothing of the other business may stay on screen
      router.push("/home");
    } catch {
      setFailed(true);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="rounded-lg bg-nav-2 px-3 py-2.5">
      <p className="text-[11px] font-semibold tracking-wider text-nav-muted uppercase">Business</p>
      {me.memberships.length > 1 ? (
        <select
          aria-label="Business"
          className="-ml-1 w-full truncate rounded bg-nav-2 py-0.5 text-sm font-medium text-nav-text"
          value={me.active_organization_id ?? ""}
          disabled={busy}
          onChange={(e) => void open(e.target.value)}
        >
          {me.memberships.map((m) => (
            <option key={m.organization_id} value={m.organization_id}>
              {m.organization_name}
            </option>
          ))}
        </select>
      ) : (
        <p className="truncate text-sm font-medium text-nav-text">{active?.organization_name ?? "Your business"}</p>
      )}
      {failed && (
        <p role="alert" className="text-xs text-nav-text">
          Couldn&apos;t switch. Try again.
        </p>
      )}
    </div>
  );
}
