import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import type { AgentConfig } from "@/features/agents/api";
import { liveState } from "@/features/agents/live";
import { BusinessSection } from "@/features/agents/sections";
import { canManage, GRANTABLE } from "@/features/team/roles";
import { callName } from "@/lib/names";

describe("whether an agent can take calls", () => {
  const published = { id: "a", published_version_id: "v" };
  it("needs a published version and a connected number", () => {
    expect(liveState({ id: "a", published_version_id: null }, [{ agent_id: "a", status: "active" }])).toBe("draft");
    expect(liveState(published, undefined)).toBe("published");
    expect(liveState(published, [{ agent_id: "b", status: "active" }])).toBe("published");
    expect(liveState(published, [{ agent_id: "a", status: "error" }])).toBe("published");
    expect(liveState(published, [{ agent_id: "a", status: "active" }])).toBe("answering");
  });
});

describe("opening hours", () => {
  it("warns when every day is closed, and offers usual hours", () => {
    const config = { business: { name: "Rao Dental", timezone: "Asia/Kolkata", hours: {} } } as unknown as AgentConfig;
    const update = vi.fn();
    render(
      <QueryClientProvider client={new QueryClient()}>
        <BusinessSection config={config} update={update} advanced={false} />
      </QueryClientProvider>,
    );
    expect(screen.getByText(/Every day is closed/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Monday to Saturday, 9 am to 6 pm" }));
    const next = update.mock.calls[0]![0](config) as AgentConfig;
    expect(Object.keys(next.business.hours)).toEqual(["mon", "tue", "wed", "thu", "fri", "sat"]);
  });
});

describe("names and roles", () => {
  it("doesn't greet a doctor as just Dr", () => {
    expect(callName("Dr Meera Rao")).toBe("Dr Meera");
    expect(callName("Ajay Goyal")).toBe("Ajay");
    expect(callName("")).toBe("");
  });
  it("only offers what the API allows", () => {
    expect(GRANTABLE.MANAGER).not.toContain("ADMIN");
    expect(canManage("MANAGER", "MANAGER")).toBe(false);
    expect(canManage("MANAGER", "VIEWER")).toBe(true);
    expect(canManage("OWNER", "OWNER")).toBe(true);
  });
});
