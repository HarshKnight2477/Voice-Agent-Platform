import { Logo, LogoMark } from "@/components/brand/logo";
import { BRAND } from "@/lib/brand";

const EXCHANGE = [
  { who: "caller", text: "Hi, do you have a table for four tonight?" },
  { who: "agent", text: "We do! I can offer 7:30 or 8 pm. Which suits you?" },
  { who: "caller", text: "7:30 please, name's Raj." },
  { who: "agent", text: "Booked: Tuesday at 7:30 pm for four, under Raj. See you then!" },
] as const;

/** The left side of sign-in and sign-up: what the product does, shown not told. */
export function BrandPanel() {
  return (
    <aside className="relative hidden overflow-hidden bg-nav p-12 text-nav-text lg:flex lg:flex-col">
      <div
        aria-hidden
        className="pointer-events-none absolute -top-32 -right-32 size-[28rem] rounded-full opacity-40 blur-3xl"
        style={{ background: "radial-gradient(circle, var(--primary), transparent 65%)" }}
      />
      <div
        aria-hidden
        className="pointer-events-none absolute -bottom-40 -left-24 size-[26rem] rounded-full opacity-25 blur-3xl"
        style={{ background: "radial-gradient(circle, var(--accent), transparent 65%)" }}
      />
      <Logo tone="light" />
      <div className="relative mt-auto max-w-md">
        <p className="text-xs font-semibold tracking-wider text-accent uppercase">AI receptionist</p>
        <h2 className="mt-3 font-display text-4xl leading-tight font-semibold">
          Every call answered, every booking made.
        </h2>
        <p className="mt-3 text-nav-muted">{BRAND.tagline} In English and Hindi, day and night.</p>
        <ol className="mt-8 space-y-3" aria-label="Example call">
          {EXCHANGE.map((line, i) => (
            <li key={i} className={line.who === "agent" ? "flex items-end gap-2" : "flex justify-end"}>
              {line.who === "agent" && <LogoMark className="size-7 shrink-0" />}
              <span
                className={
                  line.who === "agent"
                    ? "max-w-[80%] rounded-2xl rounded-bl-sm bg-nav-2 px-4 py-2.5 text-sm"
                    : "max-w-[80%] rounded-2xl rounded-br-sm bg-primary px-4 py-2.5 text-sm text-white"
                }
              >
                {line.text}
              </span>
            </li>
          ))}
        </ol>
      </div>
      <p className="relative mt-10 text-xs text-nav-muted">Runs on your own phone numbers. Your data stays yours.</p>
    </aside>
  );
}
