"use client";

// The pages that account emails link to: confirm email, reset password, accept an invitation,
// plus the form that asks for a reset link. Each link carries a one-time token in ?token=.

import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useEffect, useRef, useState, type FormEvent } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { Button } from "@/components/ui/button";
import { Alert } from "@/components/ui/card";
import { Field, Input } from "@/components/ui/field";
import { AuthLayout, linkButton, problemText } from "@/features/auth/auth-layout";
import { useMe } from "@/features/auth/session";
import { api, ApiError, unwrap } from "@/lib/api/client";

const MISSING_TOKEN = "This link is incomplete. Open it again from the email, or ask for a new one.";

function useToken(): string {
  return useSearchParams().get("token") ?? "";
}

export function VerifyEmail() {
  const token = useToken();
  const qc = useQueryClient();
  const [state, setState] = useState<"working" | "done" | "signed-out" | { error: string }>(
    token ? "working" : { error: MISSING_TOKEN },
  );
  const sent = useRef(false); // the token works once: never send it twice

  useEffect(() => {
    if (!token || sent.current) return;
    sent.current = true;
    api
      .POST("/api/v1/auth/verify-email", { body: { token } })
      .then((r) => {
        unwrap(r);
        void qc.invalidateQueries({ queryKey: ["me"] });
        setState("done");
      })
      .catch((err: unknown) =>
        setState(err instanceof ApiError && err.status === 401 ? "signed-out" : { error: problemText(err) }),
      );
  }, [token, qc]);

  if (state === "working") {
    return (
      <AuthLayout title="Confirming your email">
        <p role="status" className="text-sm text-muted">
          One moment…
        </p>
      </AuthLayout>
    );
  }
  if (state === "signed-out") {
    const here = `/verify-email?token=${encodeURIComponent(token)}`;
    return (
      <AuthLayout title="Sign in to confirm" intro="Sign in with the account this link was sent for, and it is confirmed.">
        <Link className={linkButton} href={`/sign-in?next=${encodeURIComponent(here)}`}>
          Sign in
        </Link>
      </AuthLayout>
    );
  }
  if (state === "done") {
    return (
      <AuthLayout title="Email confirmed" intro="Thanks. Your email address is confirmed.">
        <Link className={linkButton} href="/home">
          Go to your dashboard
        </Link>
      </AuthLayout>
    );
  }
  return (
    <AuthLayout title="Couldn't confirm your email">
      <Alert>{state.error}</Alert>
      <Link className={linkButton} href="/home">
        Go to your dashboard
      </Link>
    </AuthLayout>
  );
}

export function ForgotPassword() {
  const [busy, setBusy] = useState(false);
  const [sentTo, setSentTo] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  async function onSubmit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const email = String(new FormData(e.currentTarget).get("email") ?? "").trim();
    if (!email) {
      setError("Enter the email address you sign in with.");
      return;
    }
    setBusy(true);
    setError(null);
    try {
      unwrap(await api.POST("/api/v1/auth/password-reset/request", { body: { email } }));
      setSentTo(email);
    } catch (err) {
      setError(problemText(err));
    } finally {
      setBusy(false);
    }
  }

  if (sentTo) {
    return (
      <AuthLayout title="Check your email">
        <Alert tone="success">
          If {sentTo} has an account, a link to choose a new password is on its way. It works once
          and expires soon.
        </Alert>
        <p className="text-center text-sm">
          <Link className="font-medium text-primary hover:underline" href="/sign-in">
            Back to sign in
          </Link>
        </p>
      </AuthLayout>
    );
  }
  return (
    <AuthLayout title="Reset your password" intro="We'll email you a link to choose a new one.">
      {error && <Alert>{error}</Alert>}
      <form className="space-y-4" onSubmit={onSubmit} noValidate>
        <Field label="Email">
          {(p) => <Input {...p} name="email" type="email" autoComplete="email" required />}
        </Field>
        <Button type="submit" size="lg" className="w-full" loading={busy}>
          Send reset link
        </Button>
      </form>
      <p className="text-center text-sm">
        <Link className="font-medium text-primary hover:underline" href="/sign-in">
          Back to sign in
        </Link>
      </p>
    </AuthLayout>
  );
}

export function ResetPassword() {
  const token = useToken();
  const qc = useQueryClient();
  const [busy, setBusy] = useState(false);
  const [done, setDone] = useState(false);
  const [error, setError] = useState<string | null>(token ? null : MISSING_TOKEN);
  const [fieldErrors, setFieldErrors] = useState<Record<string, string>>({});

  async function onSubmit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const form = new FormData(e.currentTarget);
    const password = String(form.get("password") ?? "");
    const again = String(form.get("password_again") ?? "");
    setError(null);
    setFieldErrors({});
    if (password !== again) {
      setFieldErrors({ password_again: "The two passwords don't match." });
      return;
    }
    setBusy(true);
    try {
      unwrap(
        await api.POST("/api/v1/auth/password-reset/confirm", {
          body: { token, new_password: password },
        }),
      );
      qc.clear(); // every session was signed out
      setDone(true);
    } catch (err) {
      if (err instanceof ApiError && err.problem.code === "weak_password") {
        setFieldErrors({ password: err.problem.detail ?? err.problem.title });
      } else {
        setError(problemText(err));
      }
    } finally {
      setBusy(false);
    }
  }

  if (done) {
    return (
      <AuthLayout
        title="Password changed"
        intro="You're signed out everywhere. Sign in with your new password."
      >
        <Link className={linkButton} href="/sign-in">
          Sign in
        </Link>
      </AuthLayout>
    );
  }
  return (
    <AuthLayout title="Choose a new password">
      {error && <Alert>{error}</Alert>}
      <form className="space-y-4" onSubmit={onSubmit} noValidate>
        <Field label="New password" hint="At least 12 characters." error={fieldErrors.password}>
          {(p) => <Input {...p} name="password" type="password" autoComplete="new-password" required />}
        </Field>
        <Field label="New password again" error={fieldErrors.password_again}>
          {(p) => (
            <Input {...p} name="password_again" type="password" autoComplete="new-password" required />
          )}
        </Field>
        <Button type="submit" size="lg" className="w-full" loading={busy} disabled={!token}>
          Change password
        </Button>
      </form>
      <p className="text-center text-sm">
        <Link className="font-medium text-primary hover:underline" href="/forgot-password">
          Ask for a new link
        </Link>
      </p>
    </AuthLayout>
  );
}

export function AcceptInvitation() {
  const token = useToken();
  const router = useRouter();
  const qc = useQueryClient();
  const { data: me, isLoading } = useMe();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(token ? null : MISSING_TOKEN);
  const here = `/accept-invitation?token=${encodeURIComponent(token)}`;

  async function accept() {
    setBusy(true);
    setError(null);
    try {
      const joined = unwrap(await api.POST("/api/v1/invitations/accept", { body: { token } }));
      // Open the business just joined.
      unwrap(
        await api.POST("/api/v1/auth/switch-organization", {
          body: { organization_id: joined.organization_id },
        }),
      );
      qc.clear();
      router.replace("/home");
    } catch (err) {
      setError(problemText(err));
      setBusy(false);
    }
  }

  if (isLoading) {
    return (
      <AuthLayout title="Join the team">
        <p role="status" className="text-sm text-muted">
          One moment…
        </p>
      </AuthLayout>
    );
  }
  if (!me) {
    return (
      <AuthLayout
        title="Join the team"
        intro="You've been invited to help run a business's voice agents. Sign in with the email address the invitation was sent to."
      >
        {error && <Alert>{error}</Alert>}
        <Link className={linkButton} href={`/sign-in?next=${encodeURIComponent(here)}`}>
          Sign in to accept
        </Link>
        <p className="text-center text-sm text-muted">
          No account yet?{" "}
          <Link className="font-medium text-primary hover:underline" href={`/sign-up?invitation=${encodeURIComponent(token)}`}>
            Create one
          </Link>
        </p>
      </AuthLayout>
    );
  }
  return (
    <AuthLayout
      title="Join the team"
      intro={`You're signed in as ${me.email}. Accept to join the business that invited you.`}
    >
      {error && <Alert>{error}</Alert>}
      <Button size="lg" className="w-full" loading={busy} disabled={!token} onClick={accept}>
        Accept invitation
      </Button>
    </AuthLayout>
  );
}
