import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AllowanceNotice, type Usage, UsageCard } from "@/features/usage/usage-card";

let usage: Usage;
vi.mock("@tanstack/react-query", () => ({ useQuery: () => ({ data: usage }) }));
vi.mock("@/features/agents/queries", () => ({ useOrgKey: () => "org" }));

afterEach(cleanup);
beforeEach(() => {
  usage = {
    month_start: "2026-12-01T00:00:00+05:30",
    resets_at: "2027-01-01T00:00:00+05:30",
    timezone: "Asia/Kolkata",
    minutes_used: 412.4,
    minutes_limit: 1000,
    allowance_used: 0.41,
    allowance_used_up: false,
    calls_now: 2,
    calls_at_once: 10,
  };
});

describe("this month's usage", () => {
  it("shows minutes, allowance and lines", () => {
    const { container } = render(<UsageCard />);
    expect(container).toHaveTextContent("412 of 1,000 call minutes");
    expect(container).toHaveTextContent("2 of 10 lines in use now");
    expect(screen.getByRole("progressbar")).toHaveAttribute("aria-valuenow", "41");
  });

  it("has no bar when there is no limit", () => {
    usage = { ...usage, minutes_limit: null, allowance_used: null };
    render(<UsageCard />);
    expect(screen.queryByRole("progressbar")).toBeNull();
  });

  it("warns only when the allowance is running out, and says what stops", () => {
    const { rerender, container } = render(<AllowanceNotice />);
    expect(container).toBeEmptyDOMElement();
    usage = { ...usage, allowance_used: 0.85 };
    rerender(<AllowanceNotice />);
    expect(screen.getByRole("status")).toHaveTextContent("You've used 85%");
    usage = { ...usage, allowance_used: 1.2, allowance_used_up: true };
    rerender(<AllowanceNotice />);
    expect(screen.getByRole("status")).toHaveTextContent("Incoming calls are still answered");
  });
});
