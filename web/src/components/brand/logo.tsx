import { BRAND } from "@/lib/brand";
import { cn } from "@/lib/cn";

/** The mark: five voice bars in a rounded square; saffron accent on the middle bar. */
export function LogoMark({ className, animated = false }: { className?: string; animated?: boolean }) {
  const bars = [0.45, 0.75, 1, 0.75, 0.45];
  return (
    <span
      aria-hidden
      className={cn("inline-flex size-8 items-center justify-center gap-[3px] rounded-lg bg-primary", className)}
    >
      {bars.map((h, i) => (
        <span
          key={i}
          className={cn("w-[3px] rounded-full", i === 2 ? "bg-accent" : "bg-white/90", animated && "wave-bar")}
          style={{ height: `${h * 60}%`, animationDelay: animated ? `${i * 0.12}s` : undefined }}
        />
      ))}
    </span>
  );
}

export function Logo({ className, tone = "default" }: { className?: string; tone?: "default" | "light" }) {
  return (
    <span className={cn("inline-flex items-center gap-2.5", className)}>
      <LogoMark />
      <span className={cn("font-display text-xl font-semibold tracking-tight", tone === "light" ? "text-nav-text" : "text-text")}>
        {BRAND.name}
      </span>
    </span>
  );
}
