"use client";

import { useState } from "react";
import { cn } from "@/lib/cn";

export type Bar = {
  key: string;
  /** Short label under the bar (only some are shown, so they never collide). */
  label: string;
  value: number;
  /** Lines in the hover tooltip; the first is the title. */
  details: string[];
};

/**
 * One series of bars (one hue, so no legend: the card title names it). Thin bars with a
 * rounded top on a recessive baseline and gridlines; hovering or focusing a column shows
 * its tooltip. The hit target is the whole column, not just the bar.
 */
export function BarChart({ bars, label, height = 180 }: { bars: Bar[]; label: string; height?: number }) {
  const [active, setActive] = useState<number | null>(null);
  const max = Math.max(1, ...bars.map((b) => b.value));
  const top = niceMax(max);
  const every = Math.max(1, Math.ceil(bars.length / 7));
  return (
    <div className="relative" role="img" aria-label={label}>
      <div className="flex gap-2">
        <div className="flex w-6 flex-col justify-between text-right text-xs text-muted tabular-nums" style={{ height }}>
          <span>{top}</span>
          <span>{top / 2}</span>
          <span>0</span>
        </div>
        <div className="relative flex-1">
          <div className="pointer-events-none absolute inset-x-0 top-0 border-t border-dashed border-border" />
          <div
            className="pointer-events-none absolute inset-x-0 border-t border-dashed border-border"
            style={{ top: height / 2 }}
          />
          <div className="flex items-end gap-0.5 border-b border-border" style={{ height }}>
            {bars.map((b, i) => (
              <button
                key={b.key}
                type="button"
                className="group relative flex h-full min-w-0 flex-1 items-end justify-center focus:outline-none"
                onMouseEnter={() => setActive(i)}
                onMouseLeave={() => setActive(null)}
                onFocus={() => setActive(i)}
                onBlur={() => setActive(null)}
                aria-label={b.details.join(", ")}
              >
                <span
                  className={cn(
                    "w-full max-w-6 rounded-t bg-primary transition-opacity",
                    active != null && active !== i && "opacity-50",
                  )}
                  style={{ height: b.value ? `${(b.value / top) * 100}%` : 0, minHeight: b.value ? 2 : 0 }}
                />
              </button>
            ))}
          </div>
          <div className="mt-1 flex gap-0.5 text-xs text-muted">
            {bars.map((b, i) => (
              <span key={b.key} className="min-w-0 flex-1 overflow-visible text-center whitespace-nowrap">
                {i % every === 0 || i === bars.length - 1 ? b.label : ""}
              </span>
            ))}
          </div>
          {active != null && bars[active] && (
            <div
              className="pointer-events-none absolute -top-2 z-10 w-max max-w-56 -translate-x-1/2 -translate-y-full rounded-lg border border-border bg-surface px-3 py-2 text-xs shadow-lg"
              style={{ left: `${((active + 0.5) / bars.length) * 100}%` }}
              role="status"
            >
              <p className="font-medium">{bars[active].details[0]}</p>
              {bars[active].details.slice(1).map((d) => (
                <p key={d} className="text-muted">
                  {d}
                </p>
              ))}
            </div>
          )}
        </div>
      </div>
    </div>
  );
}

/** A round top for the axis (1, 2, 4, 6, 10, 20, 40, ...), always even so the midline is whole. */
function niceMax(v: number): number {
  for (const step of [2, 4, 6, 10]) if (v <= step) return step;
  const mag = 10 ** Math.floor(Math.log10(v));
  for (const m of [2, 4, 6, 10]) if (v <= m * mag) return m * mag;
  return 10 * mag;
}
