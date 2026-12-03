"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState, type FormEvent } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { Logo } from "@/components/brand/logo";
import { Button } from "@/components/ui/button";
import { BrandPanel } from "@/features/auth/brand-panel";
import { Alert } from "@/components/ui/card";
import { Field, Input } from "@/components/ui/field";
import { api, ApiError, unwrap } from "@/lib/api/client";

export function AuthForm({ mode }: { mode: "sign-in" | "sign-up" }) {
  const router = useRouter();
  const qc = useQueryClient();
  const [error, setError] = useState<string | null>(null);
  const [fieldErrors, setFieldErrors] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState(false);
  const signUp = mode === "sign-up";

  async function onSubmit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const form = new FormData(e.currentTarget);
    const value = (k: string) => String(form.get(k) ?? "");
    setBusy(true);
    setError(null);
    setFieldErrors({});
    try {
      if (mode === "sign-in") {
        unwrap(await api.POST("/api/v1/auth/login", { body: { email: value("email"), password: value("password") } }));
      } else {
        unwrap(
          await api.POST("/api/v1/auth/signup", {
            body: {
              email: value("email"),
              password: value("password"),
              full_name: value("full_name"),
              organization_name: value("organization_name"),
            },
          }),
        );
      }
      qc.clear();
      router.replace(signUp ? "/agents/new" : "/home");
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

  return (
    <main className="grid min-h-screen bg-bg lg:grid-cols-[1.05fr_1fr]">
      <BrandPanel />
      <div className="flex items-center justify-center p-6 sm:p-10">
      <div className="w-full max-w-sm space-y-6">
        <div className="lg:hidden">
          <Logo />
        </div>
        <div>
          <h1 className="font-display text-3xl font-semibold tracking-tight">
            {signUp ? "Create your account" : "Welcome back"}
          </h1>
          <p className="mt-1 text-sm text-muted">
            {signUp
              ? "Set up an AI receptionist for your business in a few minutes. No card needed."
              : "Sign in to manage your agents, calls and bookings."}
          </p>
        </div>
        {error && <Alert>{error}</Alert>}
        <form className="space-y-4" onSubmit={onSubmit} noValidate>
          {signUp && (
            <>
              <Field label="Your name" error={fieldErrors.full_name}>
                {(p) => <Input {...p} name="full_name" autoComplete="name" required />}
              </Field>
              <Field label="Business name" error={fieldErrors.organization_name}>
                {(p) => <Input {...p} name="organization_name" autoComplete="organization" required />}
              </Field>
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
          <Button type="submit" size="lg" className="w-full" loading={busy}>
            {signUp ? "Create account" : "Sign in"}
          </Button>
        </form>
        <p className="text-center text-sm text-muted">
          {signUp ? "Already have an account? " : "New here? "}
          <Link className="font-medium text-primary hover:underline" href={signUp ? "/sign-in" : "/sign-up"}>
            {signUp ? "Sign in" : "Create an account"}
          </Link>
        </p>
      </div>
      </div>
    </main>
  );
}
