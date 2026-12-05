import type { ReactNode } from "react";
import { Logo } from "@/components/brand/logo";
import { BrandPanel } from "@/features/auth/brand-panel";
import { ApiError } from "@/lib/api/client";

/** The two-column frame shared by sign-in, sign-up and the pages account emails link to. */
export function AuthLayout({ title, intro, children }: { title: string; intro?: ReactNode; children: ReactNode }) {
  return (
    <main className="grid min-h-screen bg-bg lg:grid-cols-[1.05fr_1fr]">
      <BrandPanel />
      <div className="flex items-center justify-center p-6 sm:p-10">
        <div className="w-full max-w-sm space-y-6">
          <div className="lg:hidden">
            <Logo />
          </div>
          <div>
            <h1 className="font-display text-3xl font-semibold tracking-tight">{title}</h1>
            {intro && <p className="mt-1 text-sm text-muted">{intro}</p>}
          </div>
          {children}
        </div>
      </div>
    </main>
  );
}

/** A same-site path to return to after signing in, or null. Never an outside address. */
export function safeNext(value: string | null): string | null {
  if (!value || !value.startsWith("/") || value.startsWith("//") || value.startsWith("/\\")) return null;
  return value;
}

export function problemText(err: unknown): string {
  if (err instanceof ApiError) return err.problem.detail ?? err.problem.title;
  return "Couldn't reach the server. Check your connection and try again.";
}

/** Primary-button styling for a link (a next step that goes to another page). */
export const linkButton =
  "inline-flex h-12 w-full items-center justify-center rounded-lg bg-primary px-6 text-base font-medium text-primary-fg shadow-sm hover:bg-primary-strong";
