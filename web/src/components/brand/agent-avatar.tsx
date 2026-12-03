import { cn } from "@/lib/cn";

const PALETTES = [
  ["#4a3ed6", "#ef8a2b"],
  ["#1d8a59", "#4a3ed6"],
  ["#c2412d", "#ef8a2b"],
  ["#2f6fd6", "#20b2aa"],
  ["#8a3fd1", "#e2557c"],
  ["#0f766e", "#84cc16"],
];

function hash(s: string): number {
  let h = 0;
  for (const ch of s) h = (h * 31 + ch.charCodeAt(0)) >>> 0;
  return h;
}

/** A recognisable orb per agent (colour from its id, its initials on top). */
export function AgentAvatar({ id, name, size = "md", live = false }: { id: string; name: string; size?: "sm" | "md" | "lg"; live?: boolean }) {
  const [a, b] = PALETTES[hash(id) % PALETTES.length];
  const initials = name
    .split(/\s+/)
    .filter(Boolean)
    .slice(0, 2)
    .map((w) => w[0]?.toUpperCase())
    .join("");
  const sizes = { sm: "size-8 text-xs", md: "size-11 text-sm", lg: "size-16 text-lg" };
  return (
    <span className="relative inline-flex shrink-0">
      <span
        aria-hidden
        className={cn("inline-flex items-center justify-center rounded-full font-semibold text-white shadow-card", sizes[size])}
        style={{ background: `radial-gradient(circle at 30% 25%, ${b}, ${a} 70%)` }}
      >
        {initials || "AI"}
      </span>
      {live && (
        <span className="live-dot absolute -right-0.5 -bottom-0.5 size-3 rounded-full border-2 border-surface bg-success" />
      )}
    </span>
  );
}
