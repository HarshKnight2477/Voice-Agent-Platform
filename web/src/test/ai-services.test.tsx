import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { JobState, Vendor } from "@/features/platform/api";
import { VendorCard } from "@/features/platform/connect";
import { JobCard } from "@/features/platform/jobs";
import { changeText } from "@/features/platform/rules";

const calls: { method: string; path: string; body?: unknown }[] = [];
vi.mock("@/lib/api/client", () => {
  const send = (method: string) => async (path: string, init?: { body?: unknown }) => {
    calls.push({ method, path, body: init?.body });
    return { ok: true, message: "It works.", seconds: 1, detail: "", sound: null, switched: method === "PUT" };
  };
  return {
    api: { PUT: send("PUT"), POST: send("POST"), DELETE: send("DELETE") },
    unwrap: (r: unknown) => r,
    ApiError: class extends Error {},
  };
});
vi.mock("@/features/platform/api", async (original) => ({
  ...(await original<typeof import("@/features/platform/api")>()),
  useModelNames: () => ({ data: [] }),
  useRefreshPlatform: () => async () => {},
}));

afterEach(() => {
  cleanup();
  calls.length = 0;
});

const vendor = (over: Partial<Vendor> = {}): Vendor => ({
  id: "sarvam",
  name: "Sarvam AI",
  about: "",
  key_url: "https://dashboard.sarvam.ai",
  needs_address: false,
  jobs: [
    { job: "listen", models: [{ id: "ears", name: "Ears", note: "" }], any_model: false, limit: null },
    { job: "think", models: [{ id: "brain", name: "Brain", note: "" }], any_model: true, limit: null },
  ],
  connection: { key_hint: "abcd", base_url: null, trouble: null, trouble_at: null, updated_at: "2026-12-08T00:00:00Z" },
  ...over,
});
const state = (over: Partial<JobState> = {}): JobState => ({
  job: "think",
  vendor: null,
  model: null,
  own: "none",
  ready: false,
  voices: [],
  prices: {},
  ...over,
});

describe("connecting a service", () => {
  it("sends the pasted key and shows only its last characters afterwards", async () => {
    const { container } = render(<VendorCard vendor={vendor()} inUse={[]} />);
    expect(container).toHaveTextContent("Key ending in abcd");
    fireEvent.click(screen.getByRole("button", { name: /Replace key/ }));
    const key = screen.getByLabelText("API key");
    expect(key).toHaveAttribute("type", "password");
    fireEvent.change(key, { target: { value: "new-key" } });
    fireEvent.submit(key.closest("form")!);
    await waitFor(() => expect(calls).toHaveLength(1));
    expect(calls[0]).toMatchObject({ method: "PUT", body: { api_key: "new-key", base_url: null } });
  });

  it("uses one service for everything it can do, with one button", async () => {
    render(<VendorCard vendor={vendor()} inUse={[]} />);
    fireEvent.click(screen.getByRole("button", { name: "Test and use for listening, thinking" }));
    await waitFor(() => expect(screen.getAllByText(/In use\. It works\./)).toHaveLength(2));
    expect(calls.map((c) => (c.body as { model: string }).model)).toEqual(["ears", "brain"]);
  });

  it("can't remove a service that is in use", () => {
    render(<VendorCard vendor={vendor()} inUse={["listen"]} />);
    expect(screen.queryByRole("button", { name: /Remove/ })).toBeNull();
  });
});

describe("choosing what does a job", () => {
  it("asks to connect a service first", () => {
    const { container } = render(
      <JobCard state={state()} vendors={[vendor({ connection: null })]} result={null} onResult={() => {}} />,
    );
    expect(container).toHaveTextContent("Not set up");
    expect(container).toHaveTextContent("Connect a service above that does thinking.");
  });

  it("asks for the price of a typed-in model, and sends it", async () => {
    const onResult = vi.fn();
    render(<JobCard state={state()} vendors={[vendor()]} result={null} onResult={onResult} />);
    expect(screen.queryByLabelText(/US\$/)).toBeNull();
    fireEvent.change(screen.getByLabelText("Model"), { target: { value: " " } });
    fireEvent.change(screen.getByLabelText("Model name"), { target: { value: "other" } });
    fireEvent.change(screen.getByLabelText("US$ per 1M tokens in"), { target: { value: "0.5" } });
    fireEvent.change(screen.getByLabelText("US$ per 1M tokens out"), { target: { value: "2" } });
    fireEvent.click(screen.getByRole("button", { name: /Test and use/ }));
    await waitFor(() => expect(onResult).toHaveBeenLastCalledWith(expect.objectContaining({ switched: true })));
    expect(calls[0].body).toEqual({
      vendor: "sarvam",
      model: "other",
      voices: [],
      prices: { llm_input_tokens: "0.5", llm_output_tokens: "2" },
    });
  });

  it("can go back to the server's own", async () => {
    render(
      <JobCard
        state={state({ vendor: "sarvam", model: "brain", own: "ollama", ready: true })}
        vendors={[vendor()]}
        result={null}
        onResult={() => {}}
      />,
    );
    fireEvent.change(screen.getByLabelText("Service"), { target: { value: "" } });
    fireEvent.click(screen.getByRole("button", { name: /Use this server's own/ }));
    await waitFor(() => expect(calls[0]?.method).toBe("DELETE"));
  });
});

it("describes changes in words", () => {
  expect(changeText("service.switched", { job: "listen", vendor: "sarvam", model: "ears" })).toBe(
    "Listening: switched to sarvam, ears",
  );
});
