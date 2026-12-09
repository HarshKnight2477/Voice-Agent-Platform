import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { TwoStepCard } from "@/features/account/two-step";

const calls: { path: string; body?: unknown }[] = [];
let on = false;
vi.mock("@/lib/api/client", () => ({
  api: {
    GET: async () => ({ on, since: on ? "2026-12-09T00:00:00Z" : null, backup_codes_left: on ? 2 : 0 }),
    POST: async (path: string, init?: { body?: unknown }) => {
      calls.push({ path, body: init?.body });
      if (path.endsWith("/start")) return { key: "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567", setup_link: "otpauth://totp/x" };
      return { backup_codes: ["aaaaa-bbbbb", "ccccc-ddddd"] };
    },
  },
  unwrap: (r: unknown) => r,
  ApiError: class extends Error {},
}));

afterEach(() => {
  cleanup();
  calls.length = 0;
});

function show() {
  const qc = new QueryClient();
  return render(
    <QueryClientProvider client={qc}>
      <TwoStepCard />
    </QueryClientProvider>,
  );
}

describe("two-step sign-in", () => {
  it("asks for the password, shows the key in groups, then the backup codes once", async () => {
    on = false;
    show();
    fireEvent.click(await screen.findByRole("button", { name: "Turn on" }));
    fireEvent.change(screen.getByLabelText(/Your password/), { target: { value: "a-long-password-1" } });
    fireEvent.click(screen.getByRole("button", { name: "Continue" }));
    expect(await screen.findByLabelText("Setup key")).toHaveTextContent("ABCD EFGH IJKL MNOP");
    expect(calls[0]).toEqual({ path: "/api/v1/auth/two-step/start", body: { password: "a-long-password-1" } });
    fireEvent.change(screen.getByLabelText("Code from the app"), { target: { value: "123456" } });
    fireEvent.click(screen.getByRole("button", { name: "Turn on" }));
    const list = await screen.findByRole("list", { name: "Backup codes" });
    expect(list).toHaveTextContent("aaaaa-bbbbb");
    const done = screen.getByRole("button", { name: "Done" });
    expect(done).toBeDisabled();
    fireEvent.click(screen.getByLabelText(/I have saved/));
    expect(done).toBeEnabled();
  });

  it("warns when few backup codes are left and asks for a code to make new ones", async () => {
    on = true;
    show();
    expect(await screen.findByText(/2 of 10 backup codes left/)).toBeInTheDocument();
    expect(screen.getByText(/Few backup codes left/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "New backup codes" }));
    fireEvent.change(screen.getByLabelText(/Code from the app/), { target: { value: "654321" } });
    fireEvent.click(screen.getByRole("button", { name: "Make new codes" }));
    await waitFor(() => expect(calls.at(-1)).toEqual({ path: "/api/v1/auth/two-step/backup-codes", body: { code: "654321" } }));
  });
});
