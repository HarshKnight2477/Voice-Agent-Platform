import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { RetentionCard } from "@/features/calls/retention-card";

const mutate = vi.fn();
let permissions: string[];
vi.mock("@tanstack/react-query", () => ({
  useMutation: () => ({ mutate, isPending: false, isError: false }),
  useQueryClient: () => ({}),
}));
vi.mock("@/features/agents/queries", () => ({ useOrgKey: () => "org" }));
vi.mock("@/features/calls/api", () => ({ useOrganization: () => ({ data: { data_retention_days: 90 } }) }));
vi.mock("@/features/auth/session", () => ({
  useMe: () => ({ data: {} }),
  can: (_: unknown, p: string) => permissions.includes(p),
}));

afterEach(cleanup);
beforeEach(() => {
  permissions = ["org.update"];
  mutate.mockClear();
});

describe("how long conversations are kept", () => {
  it("warns before a shorter time, and changes nothing until saved", () => {
    const { container } = render(<RetentionCard />);
    expect(container).toHaveTextContent("Kept for 90 days");
    expect(screen.queryByRole("button", { name: "Save" })).toBeNull();
    fireEvent.change(screen.getByLabelText("Keep conversations for"), { target: { value: "30" } });
    expect(container).toHaveTextContent("older than 30 days will be deleted");
    expect(mutate).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(mutate).toHaveBeenCalledWith(30);
  });

  it("doesn't warn about keeping them longer", () => {
    const { container } = render(<RetentionCard />);
    fireEvent.change(screen.getByLabelText("Keep conversations for"), { target: { value: "365" } });
    expect(container).not.toHaveTextContent("will be deleted within");
  });

  it("can only be read without the permission", () => {
    permissions = [];
    render(<RetentionCard />);
    expect(screen.queryByLabelText("Keep conversations for")).toBeNull();
  });
});
