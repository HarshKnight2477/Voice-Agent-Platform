"use client";

import { BookOpen, Bot, LogOut, Phone, PhoneCall } from "lucide-react";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { useEffect, type ReactNode } from "react";
import { Spinner } from "@/components/ui/button";
import { useMe, useSignOut } from "@/features/auth/session";
import { ThemeToggle } from "@/features/shell/theme-toggle";
import { cn } from "@/lib/cn";

const nav = [
  { href: "/agents", label: "Agents", icon: Bot },
  { href: "/knowledge", label: "Knowledge", icon: BookOpen },
  { href: "/phone-numbers", label: "Phone numbers", icon: Phone },
  { href: "/calls", label: "Calls", icon: PhoneCall },
];

export function AppShell({ children }: { children: ReactNode }) {
  const { data: me, isLoading } = useMe();
  const router = useRouter();
  const path = usePathname();
  const signOut = useSignOut();

  useEffect(() => {
    if (!isLoading && me === null) router.replace("/sign-in");
  }, [isLoading, me, router]);

  if (isLoading || !me) {
    return (
      <div className="flex min-h-screen items-center justify-center">
        <Spinner className="size-6 text-muted" />
      </div>
    );
  }
  const org = me.memberships.find((m) => m.organization_id === me.active_organization_id);

  return (
    <div className="flex min-h-screen">
      <a href="#main" className="sr-only focus:not-sr-only focus:absolute focus:p-2">
        Skip to content
      </a>
      <aside className="hidden w-60 shrink-0 flex-col border-r border-border bg-surface p-3 md:flex">
        <div className="px-2 py-3">
          <p className="truncate text-sm font-semibold">{org?.organization_name ?? "Your business"}</p>
          <p className="truncate text-xs text-muted">{me.email}</p>
        </div>
        <nav aria-label="Main" className="mt-2 flex-1 space-y-1">
          {nav.map(({ href, label, icon: Icon }) => {
            const active = path.startsWith(href);
            return (
              <Link
                key={href}
                href={href}
                aria-current={active ? "page" : undefined}
                className={cn(
                  "flex items-center gap-2 rounded-md px-2 py-2 text-sm",
                  active ? "bg-surface-2 font-medium" : "text-muted hover:bg-surface-2 hover:text-text",
                )}
              >
                <Icon className="size-4" aria-hidden />
                {label}
              </Link>
            );
          })}
        </nav>
        <div className="flex items-center justify-between border-t border-border pt-3">
          <ThemeToggle />
          <button
            type="button"
            className="inline-flex items-center gap-2 rounded-md px-2 py-2 text-sm text-muted hover:bg-surface-2"
            onClick={() => signOut.mutate(undefined, { onSettled: () => router.replace("/sign-in") })}
          >
            <LogOut className="size-4" aria-hidden /> Sign out
          </button>
        </div>
      </aside>
      <div className="flex min-w-0 flex-1 flex-col">
        <header className="flex items-center justify-between border-b border-border bg-surface px-4 py-3 md:hidden">
          <p className="text-sm font-semibold">{org?.organization_name}</p>
          <nav aria-label="Main" className="flex gap-1">
            {nav.map(({ href, label, icon: Icon }) => (
              <Link key={href} href={href} aria-label={label} className="rounded-md p-2 text-muted hover:bg-surface-2">
                <Icon className="size-4" aria-hidden />
              </Link>
            ))}
          </nav>
        </header>
        <main id="main" className="mx-auto w-full max-w-5xl flex-1 p-4 md:p-8">
          {children}
        </main>
      </div>
    </div>
  );
}
