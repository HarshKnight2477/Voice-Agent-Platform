"use client";

import { useMutation } from "@tanstack/react-query";
import { Button } from "@/components/ui/button";
import { problemText } from "@/features/auth/auth-layout";
import { api, unwrap } from "@/lib/api/client";

/** Shown on every page until the address is confirmed: nothing can be changed before that. */
export function ConfirmEmail({ email }: { email: string }) {
  const resend = useMutation({ mutationFn: async () => unwrap(await api.POST("/api/v1/auth/verify-email/resend")) });
  return (
    <div role="status" className="mb-6 flex flex-wrap items-center justify-between gap-3 rounded-lg border border-warning/30 bg-warning/8 p-4 text-sm">
      <div>
        <p className="font-medium">Confirm your email address first</p>
        <p className="text-muted">
          Open the link we sent to {email}. Until then you can look around, but nothing can be saved or called.
        </p>
        {resend.isSuccess && <p className="mt-1">{resend.data.status}</p>}
        {resend.isError && <p className="mt-1 text-danger">{problemText(resend.error)}</p>}
      </div>
      {!resend.isSuccess && (
        <Button variant="secondary" size="sm" loading={resend.isPending} onClick={() => resend.mutate()}>
          Send the link again
        </Button>
      )}
    </div>
  );
}
