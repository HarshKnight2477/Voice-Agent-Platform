"use client";

import { BarChart3, BookOpen, Bot, CalendarCheck, Home, LogOut, Menu, Phone, PhoneCall, Plug, Sparkles, UserCog, X } from "lucide-react";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { useEffect, useState, type ReactNode } from "react";
import { Logo, LogoMark } from "@/components/brand/logo";
import { ConfirmEmail } from "@/features/auth/confirm-email";
import { useMe, useSignOut } from "@/features/auth/session";
import { ThemeToggle } from "@/features/shell/theme-toggle";
import { cn } from "@/lib/cn";

const NAV = [
  { href: "/home", label: "Home", icon: Home },
  { href: "/agents", label: "Agents", icon: Bot },
  { href: "/knowledge", label: "Knowledge", icon: BookOpen },
  { href: "/phone-numbers", label: "Phone numbers", icon: Phone },
  { href: "/bookings", label: "Bookings", icon: CalendarCheck },
  { href: "/calls", label: "Calls", icon: PhoneCall },
  { href: "/analytics", label: "Analytics", icon: BarChart3 },
  { href: "/integrations", label: "Integrations", icon: Plug },
];

// Only for whoever runs the platform.
const OPERATOR_NAV = { href: "/ai-services", label: "AI services", icon: Sparkles };

function NavLinks({ onNavigate }: { onNavigate?: () => void }) {
  const path = usePathname();
  const { data: me } = useMe();
  const items = me?.is_operator ? [...NAV, OPERATOR_NAV] : NAV;
  return (
    <nav aria-label="Main" className="space-y-0.5">
      {items.map(({ href, label, icon: Icon }) => {
        const active = path === href || path.startsWith(`${href}/`);
        return (
          <Link
            key={href}
            href={href}
            onClick={onNavigate}
            aria-current={active ? "page" : undefined}
            className={cn(
              "group flex items-center gap-3 rounded-lg px-3 py-2 text-sm transition-colors",
              active ? "bg-nav-2 font-medium text-nav-text" : "text-nav-muted hover:bg-nav-2/60 hover:text-nav-text",
            )}
          >
            <Icon className={cn("size-4", active ? "text-accent" : "")} aria-hidden />
            {label}
          </Link>
        );
      })}
    </nav>
  );
}

export function AppShell({ children }: { children: ReactNode }) {
  const { data: me, isLoading } = useMe();
  const router = useRouter();
  const path = usePathname();
  const signOut = useSignOut();
  const [menuOpen, setMenuOpen] = useState(false);

  useEffect(() => {
    if (!isLoading && me === null) router.replace("/sign-in");
  }, [isLoading, me, router]);
  useEffect(() => setMenuOpen(false), [path]);

  if (isLoading || !me) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-bg">
        <LogoMark animated className="size-12" />
      </div>
    );
  }
  const org = me.memberships.find((m) => m.organization_id === me.active_organization_id);
  const initials = (me.full_name || me.email).slice(0, 1).toUpperCase();
  const doSignOut = () => signOut.mutate(undefined, { onSettled: () => router.replace("/sign-in") });

  const footer = (
    <div className="space-y-3 border-t border-white/10 pt-4">
      <div className="flex items-center gap-3 px-1">
        <span className="flex size-8 items-center justify-center rounded-full bg-nav-2 text-xs font-semibold text-nav-text">
          {initials}
        </span>
        <span className="min-w-0 flex-1">
          <span className="block truncate text-sm text-nav-text">{me.full_name || "You"}</span>
          <span className="block truncate text-xs text-nav-muted">{me.email}</span>
        </span>
        <Link
          href="/account"
          aria-label="Your account"
          className="rounded-lg p-2 text-nav-muted hover:bg-nav-2 hover:text-nav-text"
        >
          <UserCog className="size-4" aria-hidden />
        </Link>
      </div>
      <div className="flex items-center justify-between">
        <ThemeToggle className="text-nav-muted hover:bg-nav-2 hover:text-nav-text" />
        <button
          type="button"
          className="inline-flex items-center gap-2 rounded-lg px-2.5 py-2 text-sm text-nav-muted hover:bg-nav-2 hover:text-nav-text"
          onClick={doSignOut}
        >
          <LogOut className="size-4" aria-hidden /> Sign out
        </button>
      </div>
    </div>
  );

  return (
    <div className="min-h-screen bg-bg md:flex">
      <a
        href="#main"
        className="sr-only z-50 rounded-md bg-surface px-3 py-2 focus:not-sr-only focus:absolute focus:top-2 focus:left-2"
      >
        Skip to content
      </a>

      {/* Desktop navigation */}
      <aside className="sticky top-0 hidden h-screen w-64 shrink-0 flex-col bg-nav px-4 py-5 md:flex">
        <Link href="/home" className="px-2">
          <Logo tone="light" />
        </Link>
        <div className="mt-6 mb-4 rounded-lg bg-nav-2 px-3 py-2.5">
          <p className="text-[11px] font-semibold tracking-wider text-nav-muted uppercase">Business</p>
          <p className="truncate text-sm font-medium text-nav-text">{org?.organization_name ?? "Your business"}</p>
        </div>
        <div className="flex-1">
          <NavLinks />
        </div>
        {footer}
      </aside>

      {/* Mobile top bar */}
      <header className="sticky top-0 z-30 flex items-center justify-between bg-nav px-4 py-3 md:hidden">
        <Link href="/home">
          <Logo tone="light" />
        </Link>
        <button
          type="button"
          className="rounded-lg p-2 text-nav-text hover:bg-nav-2"
          aria-label={menuOpen ? "Close menu" : "Open menu"}
          aria-expanded={menuOpen}
          onClick={() => setMenuOpen((o) => !o)}
        >
          {menuOpen ? <X className="size-5" /> : <Menu className="size-5" />}
        </button>
      </header>
      {menuOpen && (
        <div className="fixed inset-x-0 top-[60px] z-30 space-y-4 bg-nav px-4 pt-2 pb-5 shadow-card md:hidden">
          <p className="px-3 text-sm font-medium text-nav-text">{org?.organization_name}</p>
          <NavLinks onNavigate={() => setMenuOpen(false)} />
          {footer}
        </div>
      )}

      <main id="main" className="min-w-0 flex-1">
        <div className="mx-auto w-full max-w-6xl px-4 py-6 md:px-10 md:py-10">
          {me.must_confirm_email && <ConfirmEmail email={me.email} />}
          {children}
        </div>
      </main>
    </div>
  );
}
