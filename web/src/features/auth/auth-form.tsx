"use client";

import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useState, type FormEvent } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { Button } from "@/components/ui/button";
import { AuthLayout, linkButton, safeNext } from "@/features/auth/auth-layout";
import { Alert } from "@/components/ui/card";
import { Field, Input } from "@/components/ui/field";
import { useSignupOptions } from "@/features/auth/session";
import { api, ApiError, unwrap } from "@/lib/api/client";

export function AuthForm({ mode }: { mode: "sign-in" | "sign-up" }) {
  const router = useRouter();
  const qc = useQueryClient();
  const [error, setError] = useState<string | null>(null);
  const [fieldErrors, setFieldErrors] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState(false);
  // After a right password, for accounts with two-step sign-in: the code from the app.
  const [needsCode, setNeedsCode] = useState(false);
  const signUp = mode === "sign-up";
  // Where to go afterwards, e.g. back to an invitation link. Only paths on this site.
  const query = useSearchParams();
  const next = safeNext(query.get("next"));
  // From an invitation email: the new account joins that business instead of starting one.
  const invitation = signUp ? query.get("invitation") : null;
  const options = useSignupOptions().data;
  const closed = options?.signup === "closed" && !invitation;
  const other = (path: string) => (next ? `${path}?next=${encodeURIComponent(next)}` : path);

  async function onSubmit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const form = new FormData(e.currentTarget);
    const value = (k: string) => String(form.get(k) ?? "");
    setBusy(true);
    setError(null);
    setFieldErrors({});
    try {
      if (mode === "sign-in") {
        const result = unwrap(
          await api.POST("/api/v1/auth/login", { body: { email: value("email"), password: value("password") } }),
        );
        if (result.needs_code) {
          setNeedsCode(true);
          return;
        }
      } else {
        unwrap(
          await api.POST("/api/v1/auth/signup", {
            body: {
              email: value("email"),
              password: value("password"),
              full_name: value("full_name"),
              timezone: Intl.DateTimeFormat().resolvedOptions().timeZone,
              ...(invitation
                ? { invitation_token: invitation }
                : { organization_name: value("organization_name") }),
            },
          }),
        );
      }
      qc.clear();
      router.replace(next ?? (signUp && !invitation ? "/agents/new" : "/home"));
    } catch (err) {
      if (err instanceof ApiError) {
        setError(err.problem.detail ?? err.problem.title);
        const byField: Record<string, string> = {};
        for (const fe of err.problem.errors ?? []) byField[fe.field.split(".").pop() ?? fe.field] = fe.message;
        setFieldErrors(byField);
      } else {
        setError("Couldn't reach the server. Check your connection and try again.");
      }
    } finally {
      setBusy(false);
    }
  }

  if (needsCode) {
    return (
      <CodeStep
        onDone={() => {
          qc.clear();
          router.replace(next ?? "/home");
        }}
        onRestart={(why) => {
          setNeedsCode(false);
          setError(why ?? null);
        }}
      />
    );
  }

  if (signUp && closed) {
    return (
      <AuthLayout
        title="By invitation only"
        intro="New accounts are closed at the moment. If your team uses this already, ask them to invite you, then open the link in the invitation email."
      >
        <Link className={linkButton} href={other("/sign-in")}>
          Sign in
        </Link>
      </AuthLayout>
    );
  }

  return (
    <AuthLayout
      title={signUp ? "Create your account" : "Welcome back"}
      intro={
        !signUp
          ? "Sign in to manage your agents, calls and bookings."
          : invitation
            ? "Use the email address the invitation was sent to. You join the business that invited you right away."
            : options?.signup === "listed"
              ? "Use the email address you gave us. Other addresses can't create an account at the moment."
              : "Set up an AI receptionist for your business in a few minutes. No card needed."
      }
    >
      {error && <Alert>{error}</Alert>}
      <form className="space-y-4" onSubmit={onSubmit} noValidate>
        {signUp && (
          <>
            <Field label="Your name" error={fieldErrors.full_name}>
              {(p) => <Input {...p} name="full_name" autoComplete="name" required />}
            </Field>
            {!invitation && (
              <Field label="Business name" error={fieldErrors.organization_name}>
                {(p) => <Input {...p} name="organization_name" autoComplete="organization" required />}
              </Field>
            )}
          </>
        )}
        <Field label="Email" error={fieldErrors.email}>
          {(p) => <Input {...p} name="email" type="email" autoComplete="email" required />}
        </Field>
        <Field
          label="Password"
          error={fieldErrors.password}
          hint={signUp ? "At least 12 characters." : undefined}
        >
          {(p) => (
            <Input
              {...p}
              name="password"
              type="password"
              autoComplete={signUp ? "new-password" : "current-password"}
              required
            />
          )}
        </Field>
        {!signUp && (
          <p className="-mt-1 text-right text-sm">
            <Link className="text-primary hover:underline" href="/forgot-password">
              Forgot password?
            </Link>
          </p>
        )}
        <Button type="submit" size="lg" className="w-full" loading={busy}>
          {signUp ? "Create account" : "Sign in"}
        </Button>
      </form>
      {(signUp || !closed) && (
        <p className="text-center text-sm text-muted">
          {signUp ? "Already have an account? " : "New here? "}
          <Link
            className="font-medium text-primary hover:underline"
            href={
              invitation
                ? `/sign-in?next=${encodeURIComponent(`/accept-invitation?token=${encodeURIComponent(invitation)}`)}`
                : other(signUp ? "/sign-in" : "/sign-up")
            }
          >
            {signUp ? "Sign in" : "Create an account"}
          </Link>
        </p>
      )}
    </AuthLayout>
  );
}

/** The second step: 6 digits from the authenticator app, or one of the backup codes. */
function CodeStep({ onDone, onRestart }: { onDone: () => void; onRestart: (why?: string) => void }) {
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [backup, setBackup] = useState(false);
  const [left, setLeft] = useState<number | null>(null);

  async function onSubmit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const code = String(new FormData(e.currentTarget).get("code") ?? "");
    setBusy(true);
    setError(null);
    try {
      const done = unwrap(await api.POST("/api/v1/auth/second-step", { body: { code } }));
      if (done.backup_codes_left != null && done.backup_codes_left <= 3) {
        setLeft(done.backup_codes_left);
        setBusy(false);
        return;
      }
      onDone();
    } catch (err) {
      if (err instanceof ApiError && ["sign_in_again", "too_many_tries"].includes(err.problem.code ?? "")) {
        onRestart(err.problem.detail ?? undefined);
        return;
      }
      setError(err instanceof ApiError ? (err.problem.detail ?? err.problem.title) : "Couldn't reach the server. Try again.");
      setBusy(false);
    }
  }

  if (left !== null) {
    return (
      <AuthLayout title="You're signed in" intro={`Only ${left} backup code${left === 1 ? "" : "s"} left.`}>
        <Alert tone="warning">Make new backup codes on your Account page soon, so you can still sign in without your phone.</Alert>
        <Button size="lg" className="w-full" onClick={onDone}>
          Continue
        </Button>
      </AuthLayout>
    );
  }

  return (
    <AuthLayout
      title="Enter your code"
      intro={
        backup
          ? "Type one of the backup codes you saved when you turned on two-step sign-in. Each works once."
          : "Open your authenticator app and type the 6-digit code it shows for this site."
      }
    >
      {error && <Alert>{error}</Alert>}
      <form className="space-y-4" onSubmit={onSubmit} noValidate>
        <Field label={backup ? "Backup code" : "Code"}>
          {(p) => (
            <Input
              {...p}
              key={backup ? "backup" : "app"}
              name="code"
              autoFocus
              required
              autoComplete="one-time-code"
              inputMode={backup ? "text" : "numeric"}
              pattern={backup ? undefined : "[0-9 ]*"}
              maxLength={backup ? 20 : 7}
              placeholder={backup ? "abcde-fghjk" : "123 456"}
            />
          )}
        </Field>
        <Button type="submit" size="lg" className="w-full" loading={busy}>
          Sign in
        </Button>
      </form>
      <p className="flex justify-between text-sm">
        <button type="button" className="text-primary hover:underline" onClick={() => setBackup(!backup)}>
          {backup ? "Use the app instead" : "Lost your phone? Use a backup code"}
        </button>
        <button type="button" className="text-muted hover:underline" onClick={() => onRestart()}>
          Start over
        </button>
      </p>
    </AuthLayout>
  );
}
